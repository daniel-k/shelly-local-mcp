from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class DeviceGen(StrEnum):
    GEN1 = "gen1"
    GEN2 = "gen2"
    GEN3 = "gen3"
    UNKNOWN = "unknown"


class DeviceStatus(StrEnum):
    ONLINE = "online"
    AUTH_REQUIRED = "auth_required"
    UNREACHABLE = "unreachable"
    ERROR = "error"


@dataclass
class DiscoveredDevice:
    ip: str
    status: DeviceStatus
    device_id: str | None = None
    device_name: str | None = None
    model: str | None = None
    generation: DeviceGen = DeviceGen.UNKNOWN
    firmware_version: str | None = None
    mac: str | None = None
    auth_required: bool = False
    has_update: bool = False
    response_time_ms: float | None = None
    error: str | None = None


@dataclass
class ComponentStatus:
    key: str
    status: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)


@dataclass
class DeviceInfo:
    ip: str
    device_id: str | None = None
    device_name: str | None = None
    model: str | None = None
    generation: DeviceGen = DeviceGen.UNKNOWN
    firmware_version: str | None = None
    mac: str | None = None
    auth_required: bool = False
    has_update: bool = False
    update_version: str | None = None
    cloud_connected: bool | None = None
    mqtt_connected: bool | None = None
    wifi_ssid: str | None = None
    wifi_rssi: int | None = None
    uptime: int | None = None
    components: list[ComponentStatus] = field(default_factory=list)
    raw_status: dict = field(default_factory=dict)
    raw_config: dict = field(default_factory=dict)
    error: str | None = None
