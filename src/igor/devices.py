"""Device inventory for Igor.

Usage:
    load(path)        Load devices.yaml from path. Must be called before get/list_all.
    get(name)         Return DeviceRecord or raise UnknownDeviceError / PortBlockedError.
    list_all()        Return all devices whose port is not 1.

Credentials are never stored here. They come from environment variables at
run time. See tech.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from igor.errors import InventoryError, PortBlockedError, UnknownDeviceError

# Module-level store. None means load() has not been called yet.
_inventory: dict[str, "DeviceRecord"] | None = None


@dataclass(frozen=True)
class DeviceRecord:
    """A single device from devices.yaml."""

    name: str
    type: str
    # transport selects which driver to use: "serial" | "telnet"
    transport: str = "serial"
    # serial fields
    console_host: str = ""
    console_port: int = 0
    # telnet fields
    telnet_host: str = ""
    telnet_port: int = 0
    # snmp fields (independent of primary transport)
    snmp_host: str = ""
    snmp_port: int = 161
    # usb-serial fields (console cable plugged into this machine)
    serial_device: str = ""
    baud: int = 115200
    description: str = ""


def load(path: str | Path) -> None:
    """Load and validate devices.yaml from *path*.

    Raises InventoryError if the file is absent, unreadable, or cannot be parsed.
    """
    global _inventory
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise InventoryError(
            f"Could not load device inventory: file not found: {path}"
        )
    except OSError as exc:
        raise InventoryError(f"Could not load device inventory: {exc}") from exc

    try:
        data: list[dict[str, Any]] = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise InventoryError(f"Could not load device inventory: YAML parse error: {exc}") from exc

    if not isinstance(data, list):
        raise InventoryError(
            "Could not load device inventory: expected a YAML list of devices"
        )

    _inventory = {}
    for item in data:
        try:
            record = DeviceRecord(
                name=str(item["name"]),
                type=str(item["type"]),
                transport=str(item.get("transport", "serial")),
                console_host=str(item.get("console_host", "")),
                console_port=int(item.get("console_port", 0)),
                telnet_host=str(item.get("telnet_host", "")),
                telnet_port=int(item.get("telnet_port", 0)),
                snmp_host=str(item.get("snmp_host", "")),
                snmp_port=int(item.get("snmp_port", 161)),
                serial_device=str(item.get("serial_device", "")),
                baud=int(item.get("baud", 115200)),
                description=str(item.get("description", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise InventoryError(
                f"Could not load device inventory: malformed entry {item!r}: {exc}"
            ) from exc
        if record.transport == "usb-serial" and not record.serial_device:
            raise InventoryError(
                f"Could not load device inventory: device {record.name!r} uses "
                "transport usb-serial but has no serial_device"
            )
        _inventory[record.name] = record


def _require_loaded() -> dict[str, DeviceRecord]:
    if _inventory is None:
        raise InventoryError(
            "Could not load device inventory: load() has not been called"
        )
    return _inventory


def get(name: str) -> DeviceRecord:
    """Return the DeviceRecord for *name*.

    Raises:
        InventoryError     if load() has not been called.
        UnknownDeviceError if *name* is not in devices.yaml.
        PortBlockedError   if the device maps to console port 1 (TCP 7001).
    """
    inventory = _require_loaded()
    if name not in inventory:
        raise UnknownDeviceError(f"Unknown device: {name}")
    record = inventory[name]
    if record.console_port == 1:
        raise PortBlockedError(
            f"Port 1 is not available. Device {record.name!r} maps to TCP 7001 "
            "(the lab backbone router). Igor will not connect to it."
        )
    return record


def list_all() -> list[DeviceRecord]:
    """Return all devices whose console port is not 1.

    Raises InventoryError if load() has not been called.
    """
    inventory = _require_loaded()
    return [d for d in inventory.values() if d.console_port != 1]
