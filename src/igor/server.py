"""Igor MCP server.

Exposes tools over stdio using FastMCP:
  list_devices   — returns the device inventory (port-1 devices excluded)
  run_show       — runs a read-only show command on a named device
  snmp_get       — SNMP GET for a single OID
  snmp_walk      — SNMP WALK for an OID subtree

Data flow for run_show:
  1. devices.get(name)         → DeviceRecord or error
  2. allowlist.check(command)  → None or RefusedError → return refusal dict
  3. dispatch on device.transport:
       "serial"  → serial.run(device, cmd)
       "telnet"  → telnet.run(device, cmd)
       "usb-serial" → usb_serial.run(device, cmd)
       other     → UnknownTransportError
  4. return { output, summary, error }

All IgorErrors are caught here and returned as structured dicts; they never
propagate to FastMCP as unhandled exceptions.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

import igor.devices as devices
from igor.allowlist import check as allowlist_check
from igor.errors import IgorError, RefusedError, UnknownTransportError
import igor.transports.serial as serial
import igor.transports.telnet as telnet
import igor.transports.snmp as snmp
import igor.transports.usb_serial as usb_serial

# ---------------------------------------------------------------------------
# Boot-time setup
# ---------------------------------------------------------------------------

# The inventory is loaded lazily by main() (or by a test fixture before
# calling the tool functions directly).  Tool calls surface InventoryError
# if load() was never called.


# ---------------------------------------------------------------------------
# FastMCP application
# ---------------------------------------------------------------------------

mcp = FastMCP("igor")

# ---------------------------------------------------------------------------
# Tool: list_devices
# ---------------------------------------------------------------------------


@mcp.tool()
def list_devices() -> list[dict[str, Any]]:
    """Return all devices in the inventory, excluding port-1 devices.

    Returns a list of dicts with keys: name, type, transport, console_host,
    console_port, telnet_host, telnet_port, snmp_host, snmp_port, description.
    """
    try:
        records = devices.list_all()
    except IgorError as exc:
        return [{"error": exc.message}]
    return [
        {
            "name": r.name,
            "type": r.type,
            "transport": r.transport,
            "console_host": r.console_host,
            "console_port": r.console_port,
            "telnet_host": r.telnet_host,
            "telnet_port": r.telnet_port,
            "snmp_host": r.snmp_host,
            "snmp_port": r.snmp_port,
            "description": r.description,
        }
        for r in records
    ]


# ---------------------------------------------------------------------------
# Tool: run_show
# ---------------------------------------------------------------------------

_EMPTY_RESULT: dict[str, Any] = {"output": "", "summary": "", "error": None}


@mcp.tool()
def run_show(device_name: str, command: str) -> dict[str, Any]:
    """Run a read-only show command on a named device.

    Returns a dict with:
      output  — raw device output (empty on error or refusal)
      summary — plain-text summary suitable for the agent to relay
      error   — error message if anything went wrong, else None
    """
    result: dict[str, Any] = {"output": "", "summary": "", "error": None}

    # Step 1: resolve device
    try:
        device = devices.get(device_name)
    except IgorError as exc:
        result["error"] = exc.message
        result["summary"] = exc.message
        return result

    # Step 2: allowlist check (must run before any connection)
    try:
        allowlist_check(command)
    except RefusedError as exc:
        result["error"] = exc.message
        result["summary"] = exc.message
        return result

    # Step 3: dispatch on transport
    try:
        transport_name = device.transport
        if transport_name == "serial":
            raw_output = serial.run(device, command)
        elif transport_name == "telnet":
            raw_output = telnet.run(device, command)
        elif transport_name == "usb-serial":
            raw_output = usb_serial.run(device, command)
        else:
            raise UnknownTransportError(
                f"Unknown transport: {transport_name!r} on device {device_name!r}"
            )
    except IgorError as exc:
        result["error"] = exc.message
        result["summary"] = f"Error on {device_name}: {exc.message}"
        return result
    except Exception as exc:
        msg = f"Unexpected error on {device_name}: {exc}"
        result["error"] = msg
        result["summary"] = msg
        return result

    # Step 4: build result
    result["output"] = raw_output
    result["summary"] = (
        f"Command '{command}' on {device_name} completed successfully. "
        f"Output ({len(raw_output)} chars) is in the 'output' field."
    )
    return result


# ---------------------------------------------------------------------------
# Tool: snmp_get
# ---------------------------------------------------------------------------


@mcp.tool()
def snmp_get(device_name: str, oid: str) -> dict[str, Any]:
    """Send an SNMPv2c GET for *oid* on *device_name*.

    Returns a dict with:
      output  — '<oid> = <type>: <value>' string
      summary — one-line description
      error   — error message if anything went wrong, else None
    """
    result: dict[str, Any] = {"output": "", "summary": "", "error": None}

    # Step 1: resolve device
    try:
        device = devices.get(device_name)
    except IgorError as exc:
        result["error"] = exc.message
        result["summary"] = exc.message
        return result

    # Step 2: run SNMP GET
    try:
        raw_output = snmp.get(device, oid)
    except IgorError as exc:
        result["error"] = exc.message
        result["summary"] = f"SNMP GET error on {device_name}: {exc.message}"
        return result
    except Exception as exc:
        msg = f"Unexpected SNMP error on {device_name}: {exc}"
        result["error"] = msg
        result["summary"] = msg
        return result

    result["output"] = raw_output
    result["summary"] = f"SNMP GET {oid} on {device_name} succeeded."
    return result


# ---------------------------------------------------------------------------
# Tool: snmp_walk
# ---------------------------------------------------------------------------


@mcp.tool()
def snmp_walk(device_name: str, oid: str, row_limit: int = 100) -> dict[str, Any]:
    """Walk the OID subtree *oid* on *device_name*.

    Returns a dict with:
      output  — one row per line, truncated at row_limit
      summary — one-line description
      error   — error message if anything went wrong, else None
    """
    result: dict[str, Any] = {"output": "", "summary": "", "error": None}

    # Step 1: resolve device
    try:
        device = devices.get(device_name)
    except IgorError as exc:
        result["error"] = exc.message
        result["summary"] = exc.message
        return result

    # Step 2: run SNMP WALK
    try:
        raw_output = snmp.walk(device, oid, row_limit=row_limit)
    except IgorError as exc:
        result["error"] = exc.message
        result["summary"] = f"SNMP WALK error on {device_name}: {exc.message}"
        return result
    except Exception as exc:
        msg = f"Unexpected SNMP error on {device_name}: {exc}"
        result["error"] = msg
        result["summary"] = msg
        return result

    result["output"] = raw_output
    result["summary"] = f"SNMP WALK {oid} on {device_name} succeeded."
    return result


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    devices_path = Path(
        os.environ.get(
            "IGOR_DEVICES_PATH",
            Path(__file__).parent.parent.parent / "devices.yaml",
        )
    )
    try:
        devices.load(devices_path)
    except IgorError:
        pass  # tool calls will surface InventoryError when needed
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
