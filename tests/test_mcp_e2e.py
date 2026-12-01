"""End-to-end MCP tests.

Starts the fake switch on ephemeral ports, starts the Igor MCP server as a
subprocess over stdio using the official MCP client, and exercises the four
tools through the full transport stack.

Assertions
----------
1. list_devices — returns a list that includes "fake-switch".
2. run_show("fake-switch", "show interfaces status") — output contains the
   err-disabled line for Fa0/12.
3. snmp_get("fake-switch", "1.3.6.1.2.1.1.5.0") — output contains "OLDSW-2950".
4. run_show("fake-switch", "configure terminal") — returns a refusal that
   names the rule, with no connection made (allowlist fires first).

Design notes
------------
* The fake switch runs in a background thread (FakeSwitchServer.run()).
* The Igor server is launched as `python -m igor.server` via StdioServerParameters
  with IGOR_DEVICES_PATH pointing at a temporary devices.yaml.
* All credential env vars are passed explicitly so the subprocess doesn't
  inherit a dirty environment.
* The test is async (pytest-anyio / anyio backend), matching the MCP client's
  async context-manager API.
"""
from __future__ import annotations

import json
import os
import socket
import textwrap
import threading
import time
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def fake_switch():
    """Start FakeSwitchServer on ephemeral ports for the whole module."""
    from igor.fake.switch import FakeSwitchServer

    tcp_port = _free_tcp_port()
    udp_port = _free_udp_port()
    server = FakeSwitchServer(telnet_port=tcp_port, snmp_port=udp_port)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    # Give the event loop a moment to bind both sockets.
    time.sleep(0.3)
    yield server
    server.stop()
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def devices_yaml(tmp_path_factory, fake_switch):
    """Write a devices.yaml pointing at the fake switch's ephemeral ports."""
    tmp = tmp_path_factory.mktemp("e2e")
    p = tmp / "devices.yaml"
    p.write_text(
        textwrap.dedent(
            f"""\
            - name: fake-switch
              type: ios
              transport: telnet
              telnet_host: 127.0.0.1
              telnet_port: {fake_switch.telnet_port}
              snmp_host: 127.0.0.1
              snmp_port: {fake_switch.snmp_port}
              description: "Ephemeral fake 2950 for e2e tests"
            """
        )
    )
    return p


@pytest.fixture(scope="module")
def igor_env(devices_yaml):
    """Environment dict for the Igor subprocess.

    Starts from a minimal safe base and injects all credentials plus
    IGOR_DEVICES_PATH.  The MCP stdio_client will pass this to the process via
    StdioServerParameters.env — it merges with DEFAULT_INHERITED_ENV_VARS
    (PATH, HOME etc.) so Python can find itself.
    """
    return {
        "IGOR_DEVICES_PATH": str(devices_yaml),
        "IGOR_TELNET_USER": "igor",
        "IGOR_TELNET_PASSWORD": "igor",
        "IGOR_SNMP_COMMUNITY": "public",
        # Passthrough variables needed by the Python interpreter itself.
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
    }


# ---------------------------------------------------------------------------
# Shared helper: extract text from a CallToolResult
# ---------------------------------------------------------------------------


def _result_text(result) -> str:
    """Return the text from the first TextContent block in *result*.

    FastMCP serialises dict-returning tools as:
      result.structuredContent = <the dict>
      result.content[0].text   = json.dumps(<the dict>)

    We prefer structuredContent when available; fall back to content text.
    """
    if result.structuredContent is not None:
        return json.dumps(result.structuredContent)
    for block in result.content:
        if hasattr(block, "text"):
            return block.text
    return ""


# ---------------------------------------------------------------------------
# Tests (async, using anyio)
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_list_devices(igor_env):
    """list_devices returns a list containing 'fake-switch'."""
    import sys
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "igor.server"],
        env=igor_env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("list_devices", {})

    text = _result_text(result)
    assert not result.isError, f"list_devices returned an error: {text}"
    # The result is a JSON list; parse it and check for the device name.
    parsed = json.loads(text)
    # FastMCP wraps a list return value as {"result": [...]} in structuredContent.
    if isinstance(parsed, dict) and "result" in parsed:
        parsed = parsed["result"]
    names = [d["name"] for d in parsed] if isinstance(parsed, list) else []
    assert "fake-switch" in names, (
        f"Expected 'fake-switch' in list_devices output; got names={names!r}"
    )


@pytest.mark.anyio
async def test_run_show_interfaces_status(igor_env):
    """run_show returns device output for 'show interfaces status'."""
    import sys
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "igor.server"],
        env=igor_env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "run_show",
                {"device_name": "fake-switch", "command": "show interfaces status"},
            )

    text = _result_text(result)
    assert not result.isError, f"run_show returned an error: {text}"
    # The result dict has an "output" key with the raw device text.
    parsed = json.loads(text)
    output = parsed.get("output", "")
    assert parsed.get("error") is None, f"run_show error field set: {parsed.get('error')}"
    assert "err-disabled" in output, (
        f"Expected 'err-disabled' in show interfaces status output; got: {output!r}"
    )
    assert "Fa0/12" in output, (
        f"Expected 'Fa0/12' in show interfaces status output; got: {output!r}"
    )


@pytest.mark.anyio
async def test_snmp_get_sys_name(igor_env):
    """snmp_get returns the sysName (OLDSW-2950) from the fake switch."""
    import sys
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "igor.server"],
        env=igor_env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "snmp_get",
                {"device_name": "fake-switch", "oid": "1.3.6.1.2.1.1.5.0"},
            )

    text = _result_text(result)
    assert not result.isError, f"snmp_get returned an error: {text}"
    parsed = json.loads(text)
    output = parsed.get("output", "")
    assert parsed.get("error") is None, f"snmp_get error field set: {parsed.get('error')}"
    assert "OLDSW-2950" in output, (
        f"Expected 'OLDSW-2950' in snmp_get output; got: {output!r}"
    )


@pytest.mark.anyio
async def test_run_show_configure_refused(igor_env):
    """run_show('configure terminal') comes back as a refusal naming the rule.

    The allowlist must fire before any connection is opened, so the fake switch
    never receives a connection for this command.
    """
    import sys
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "igor.server"],
        env=igor_env,
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "run_show",
                {"device_name": "fake-switch", "command": "configure terminal"},
            )

    text = _result_text(result)
    # The tool should NOT raise an MCP-level error — it returns a structured
    # refusal in the error field of the result dict.
    parsed = json.loads(text)
    error_msg = parsed.get("error", "") or ""
    assert error_msg, (
        f"Expected a refusal in the error field; got result: {parsed!r}"
    )
    assert "Refused" in error_msg, (
        f"Expected 'Refused' in error message; got: {error_msg!r}"
    )
    assert "configure" in error_msg.lower(), (
        f"Expected the refused token 'configure' named in error; got: {error_msg!r}"
    )
    # The output field must be empty — no device output for a refused command.
    assert parsed.get("output", "") == "", (
        f"Expected empty output for refused command; got: {parsed.get('output')!r}"
    )
