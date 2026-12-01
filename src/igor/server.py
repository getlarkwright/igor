"""Igor MCP server.

Exposes two tools over stdio using FastMCP:
  list_devices   — returns the device inventory (port-1 devices excluded)
  run_show       — runs a read-only "show ..." command on a named device

Data flow for run_show:
  1. devices.get(name)         → DeviceRecord or error
  2. allowlist.check(command)  → None or RefusedError → return refusal dict
  3. serial.run(device, cmd)   → raw output string or transport error
  4. return { output, summary, error }

All IgorErrors are caught here and returned as structured dicts; they never
propagate to FastMCP as unhandled exceptions (US-6 AC-4).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

import igor.devices as devices
from igor.allowlist import check as allowlist_check
from igor.errors import IgorError, RefusedError
import igor.transports.serial as serial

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

    Returns a list of dicts with keys: name, type, console_host,
    console_port, description.
    """
    try:
        records = devices.list_all()
    except IgorError as exc:
        return [{"error": exc.message}]
    return [
        {
            "name": r.name,
            "type": r.type,
            "console_host": r.console_host,
            "console_port": r.console_port,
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

    # Step 3: run command via serial transport
    try:
        raw_output = serial.run(device, command)
    except IgorError as exc:
        result["error"] = exc.message
        result["summary"] = f"Error on {device_name}: {exc.message}"
        return result
    except Exception as exc:
        msg = f"Unexpected error on {device_name}: {exc}"
        result["error"] = msg
        result["summary"] = msg
        return result

    # Step 4: build result (US-6 AC-3, US-5 AC-3)
    result["output"] = raw_output
    result["summary"] = (
        f"Command '{command}' on {device_name} completed successfully. "
        f"Output ({len(raw_output)} chars) is in the 'output' field."
    )
    return result


# ---------------------------------------------------------------------------
# Entry point (US-6 AC-5 — stdio transport)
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
