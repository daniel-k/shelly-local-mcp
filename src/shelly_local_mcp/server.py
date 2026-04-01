from __future__ import annotations

import dataclasses
import os
from enum import StrEnum
from typing import Any

from fastmcp import FastMCP

from .client import ShellyClient, parse_targets
from .models import DeviceGen

mcp = FastMCP(
    "Shelly Local",
    instructions=(
        "MCP server for discovering and managing Shelly devices on the local network. "
        "Supports Gen1, Gen2, and Gen3 Shelly devices via their local HTTP/RPC APIs. "
        "No cloud connection required."
    ),
)

_client: ShellyClient | None = None


def _get_client() -> ShellyClient:
    global _client
    if _client is None:
        timeout = float(os.environ.get("SHELLY_TIMEOUT", "5"))
        passwords_raw = os.environ.get("SHELLY_PASSWORDS", "")
        passwords: dict[str, str] = {}
        for entry in passwords_raw.split(","):
            entry = entry.strip()
            if "=" in entry:
                ip, pw = entry.split("=", 1)
                passwords[ip.strip()] = pw.strip()
        _client = ShellyClient(timeout=timeout, auth_passwords=passwords)
    return _client


def _to_dict(obj: Any) -> Any:
    if isinstance(obj, list):
        return [_to_dict(item) for item in obj]
    if isinstance(obj, StrEnum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        result = {}
        for f in dataclasses.fields(obj):
            val = getattr(obj, f.name)
            result[f.name] = _to_dict(val)
        return result
    if isinstance(obj, dict):
        return {k: _to_dict(v) for k, v in obj.items()}
    return obj


# ── Discovery ───────────────────────────────────────────────────────


@mcp.tool()
async def discover_devices(
    targets: list[str] | None = None,
    use_mdns: bool = True,
    mdns_duration: float = 5.0,
    max_concurrent: int = 50,
) -> dict[str, Any]:
    """Discover Shelly devices on the local network.

    Can use mDNS discovery and/or scan specific IP targets.
    Targets support single IPs (192.168.1.100), ranges (192.168.1.1-254),
    and CIDR notation (192.168.1.0/24).

    Args:
        targets: IP addresses, ranges, or CIDR blocks to scan.
        use_mdns: Use mDNS to discover devices (default: true).
        mdns_duration: How long to listen for mDNS announcements in seconds.
        max_concurrent: Max concurrent IP probes when scanning targets.
    """
    client = _get_client()
    all_ips: set[str] = set()

    if use_mdns:
        mdns_ips = await client.discover_mdns(duration=mdns_duration)
        all_ips.update(mdns_ips)

    if targets:
        expanded = parse_targets(targets)
        all_ips.update(expanded)

    if not all_ips:
        return {
            "devices": [],
            "count": 0,
            "note": "No IPs to scan. Provide targets or enable mDNS.",
        }

    devices = await client.scan_ips(sorted(all_ips), max_concurrent=max_concurrent)
    return {
        "devices": _to_dict(devices),
        "count": len(devices),
    }


# ── Device info ─────────────────────────────────────────────────────


@mcp.tool()
async def get_device_info(ip: str) -> dict[str, Any]:
    """Get detailed information about a specific Shelly device.

    Retrieves device identity, firmware version, network status, component
    list, update availability, and full status/config data. Works with
    Gen1, Gen2, and Gen3 Shelly devices.

    Args:
        ip: IP address of the Shelly device.
    """
    client = _get_client()
    info = await client.get_device_info(ip)

    result = _to_dict(info)

    if info.generation in (DeviceGen.GEN2, DeviceGen.GEN3) and info.components:
        summary: dict[str, int] = {}
        for comp in info.components:
            comp_type = comp.key.split(":")[0] if ":" in comp.key else comp.key
            summary[comp_type] = summary.get(comp_type, 0) + 1
        result["component_summary"] = summary

    return result
