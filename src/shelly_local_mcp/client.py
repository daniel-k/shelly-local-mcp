from __future__ import annotations

import asyncio
import ipaddress
import time
import uuid
from typing import Any

import aiohttp
from zeroconf import ServiceStateChange, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

from .models import (
    ComponentStatus,
    DeviceGen,
    DeviceInfo,
    DeviceStatus,
    DiscoveredDevice,
)

MDNS_SERVICE_TYPES = ["_shelly._tcp.local.", "_http._tcp.local."]


def parse_targets(targets: list[str]) -> list[str]:
    """Expand target specifications (single IPs, ranges, CIDR) into a list of IPs."""
    ips: list[str] = []
    for target in targets:
        target = target.strip()
        if "/" in target:
            network = ipaddress.ip_network(target, strict=False)
            if network.prefixlen >= 25:
                ips.extend(str(h) for h in network.hosts())
            else:
                ips.extend(str(h) for h in network.hosts())
        elif "-" in target:
            parts = target.split("-", 1)
            base_ip = parts[0].strip()
            end = parts[1].strip()
            base = ipaddress.ip_address(base_ip)
            if "." in end:
                end_ip = ipaddress.ip_address(end)
            else:
                octets = str(base).split(".")
                octets[3] = end
                end_ip = ipaddress.ip_address(".".join(octets))
            current = int(base)
            last = int(end_ip)
            while current <= last:
                ips.append(str(ipaddress.ip_address(current)))
                current += 1
        else:
            ipaddress.ip_address(target)
            ips.append(target)
    return ips


class ShellyClient:
    """Async client for discovering and querying local Shelly devices."""

    def __init__(self, timeout: float = 5.0, auth_passwords: dict[str, str] | None = None) -> None:
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._auth_passwords = auth_passwords or {}

    # ── mDNS discovery ──────────────────────────────────────────────

    async def discover_mdns(self, duration: float = 5.0) -> list[str]:
        """Discover Shelly device IPs via mDNS."""
        found_ips: set[str] = set()
        _background_tasks: set[asyncio.Task[None]] = set()
        aiozc = AsyncZeroconf()

        def on_state_change(
            zeroconf: Zeroconf,
            service_type: str,
            name: str,
            state_change: ServiceStateChange,
        ) -> None:
            if state_change is not ServiceStateChange.Added:
                return
            lower = name.lower()
            if "shelly" not in lower and "allterco" not in lower:
                return
            _background_tasks.add(asyncio.ensure_future(_resolve(zeroconf, service_type, name)))

        async def _resolve(zeroconf: Zeroconf, service_type: str, name: str) -> None:
            info = AsyncServiceInfo(service_type, name)
            if await info.async_request(zeroconf, 3000):
                for addr in info.parsed_scoped_addresses():
                    found_ips.add(addr)

        browser = AsyncServiceBrowser(
            aiozc.zeroconf, MDNS_SERVICE_TYPES, handlers=[on_state_change]
        )
        await asyncio.sleep(duration)
        await browser.async_cancel()
        await aiozc.async_close()
        return sorted(found_ips)

    # ── IP-range scanning ───────────────────────────────────────────

    async def scan_ips(self, ips: list[str], max_concurrent: int = 50) -> list[DiscoveredDevice]:
        """Probe a list of IPs for Shelly devices concurrently."""
        sem = asyncio.Semaphore(max_concurrent)

        async def _probe(ip: str) -> DiscoveredDevice | None:
            async with sem:
                return await self._probe_device(ip)

        results = await asyncio.gather(*[_probe(ip) for ip in ips], return_exceptions=True)
        return [r for r in results if isinstance(r, DiscoveredDevice)]

    async def _probe_device(self, ip: str) -> DiscoveredDevice | None:
        """Try to identify a Shelly device at the given IP."""
        t0 = time.monotonic()
        try:
            data = await self._http_get(ip, "/shelly")
        except Exception:
            return None

        elapsed_ms = (time.monotonic() - t0) * 1000
        if not isinstance(data, dict):
            return None

        gen = self._detect_gen(data)
        auth_required = data.get("auth_en", False)

        return DiscoveredDevice(
            ip=ip,
            status=DeviceStatus.AUTH_REQUIRED if auth_required else DeviceStatus.ONLINE,
            device_id=data.get("id"),
            device_name=data.get("name"),
            model=data.get("model") or data.get("type"),
            generation=gen,
            firmware_version=data.get("fw_id") or data.get("fw"),
            mac=data.get("mac"),
            auth_required=auth_required,
            response_time_ms=round(elapsed_ms, 1),
        )

    # ── Full device info ────────────────────────────────────────────

    async def get_device_info(self, ip: str) -> DeviceInfo:
        """Retrieve comprehensive information about a Shelly device."""
        try:
            shelly_data = await self._http_get(ip, "/shelly")
        except Exception as exc:
            return DeviceInfo(ip=ip, error=f"Cannot reach device: {exc}")

        gen = self._detect_gen(shelly_data)
        auth_required = shelly_data.get("auth_en", False)

        info = DeviceInfo(
            ip=ip,
            device_id=shelly_data.get("id"),
            device_name=shelly_data.get("name"),
            model=shelly_data.get("model") or shelly_data.get("type"),
            generation=gen,
            firmware_version=shelly_data.get("fw_id") or shelly_data.get("fw"),
            mac=shelly_data.get("mac"),
            auth_required=auth_required,
        )

        if gen in (DeviceGen.GEN2, DeviceGen.GEN3):
            await self._enrich_gen2(ip, info, auth_required)
        else:
            await self._enrich_gen1(ip, info)

        return info

    async def _enrich_gen2(self, ip: str, info: DeviceInfo, auth_required: bool) -> None:
        """Enrich DeviceInfo with Gen2/Gen3 RPC data."""
        auth = self._get_digest_auth(ip) if auth_required else None

        device_info = await self._rpc(ip, "Shelly.GetDeviceInfo", auth=auth)
        if device_info:
            info.device_name = device_info.get("name") or info.device_name
            info.device_id = device_info.get("id") or info.device_id
            info.mac = device_info.get("mac") or info.mac
            info.firmware_version = device_info.get("fw_id") or info.firmware_version

        status = await self._rpc(ip, "Shelly.GetStatus", auth=auth)
        if status:
            info.raw_status = status
            sys_status = status.get("sys", {})
            info.uptime = sys_status.get("uptime")
            wifi_status = status.get("wifi", {})
            info.wifi_ssid = wifi_status.get("ssid")
            info.wifi_rssi = wifi_status.get("rssi")
            cloud_status = status.get("cloud", {})
            info.cloud_connected = cloud_status.get("connected")
            mqtt_status = status.get("mqtt", {})
            info.mqtt_connected = mqtt_status.get("connected")

        config_resp = await self._rpc(ip, "Shelly.GetConfig", auth=auth)
        if config_resp:
            info.raw_config = config_resp

        update = await self._rpc(ip, "Shelly.CheckForUpdate", auth=auth)
        if update:
            stable = update.get("stable")
            if stable and stable.get("version"):
                info.has_update = True
                info.update_version = stable["version"]

        components = await self._rpc(ip, "Shelly.GetComponents", auth=auth)
        if components and "components" in components:
            for comp in components["components"]:
                info.components.append(
                    ComponentStatus(
                        key=comp.get("key", ""),
                        status=comp.get("status", {}),
                        config=comp.get("config", {}),
                    )
                )

    async def _enrich_gen1(self, ip: str, info: DeviceInfo) -> None:
        """Enrich DeviceInfo with Gen1 HTTP data."""
        status = await self._http_get_safe(ip, "/status")
        if status:
            info.raw_status = status
            info.uptime = status.get("uptime")
            wifi = status.get("wifi_sta", {})
            info.wifi_ssid = wifi.get("ssid")
            info.wifi_rssi = wifi.get("rssi")
            info.cloud_connected = status.get("cloud", {}).get("connected")
            info.mqtt_connected = status.get("mqtt", {}).get("connected")
            if status.get("has_update"):
                info.has_update = True

        settings = await self._http_get_safe(ip, "/settings")
        if settings:
            info.raw_config = settings
            info.device_name = settings.get("name") or info.device_name

    # ── HTTP helpers ────────────────────────────────────────────────

    async def _http_get(self, ip: str, path: str) -> dict[str, Any]:
        url = f"http://{ip}{path}"
        async with (
            aiohttp.ClientSession(timeout=self._timeout) as session,
            session.get(url) as resp,
        ):
            resp.raise_for_status()
            return await resp.json(content_type=None)

    async def _http_get_safe(self, ip: str, path: str) -> dict[str, Any] | None:
        try:
            return await self._http_get(ip, path)
        except Exception:
            return None

    async def _rpc(
        self,
        ip: str,
        method: str,
        params: dict[str, Any] | None = None,
        auth: aiohttp.BasicAuth | None = None,
    ) -> dict[str, Any] | None:
        """Call a Shelly Gen2/Gen3 RPC method."""
        url = f"http://{ip}/rpc"
        payload: dict[str, Any] = {"id": str(uuid.uuid4()), "method": method}
        if params:
            payload["params"] = params
        try:
            async with (
                aiohttp.ClientSession(timeout=self._timeout) as session,
                session.post(url, json=payload, auth=auth) as resp,
            ):
                if resp.status == 401:
                    return None
                resp.raise_for_status()
                body = await resp.json(content_type=None)
                return body.get("result") if isinstance(body, dict) else None
        except Exception:
            return None

    # ── Helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _detect_gen(shelly_data: dict[str, Any]) -> DeviceGen:
        gen = shelly_data.get("gen")
        if gen == 2:
            return DeviceGen.GEN2
        if gen == 3:
            return DeviceGen.GEN3
        if gen is None and "type" in shelly_data:
            return DeviceGen.GEN1
        return DeviceGen.UNKNOWN

    def _get_digest_auth(self, ip: str) -> aiohttp.BasicAuth | None:
        password = self._auth_passwords.get(ip)
        if password:
            return aiohttp.BasicAuth("admin", password)
        return None
