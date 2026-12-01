"""Integration smoke test.

Starts the fake console, calls run_show end-to-end through the server layer,
and asserts that raw device output appears in the result.

Uses dummy credentials only — no real hardware or env vars needed.

Covers US-1 AC-5, US-2 AC-3, US-3 AC-5, US-5 AC-3, US-6 AC-3 and US-6 AC-5.
"""
from __future__ import annotations

import os
import socket
import textwrap
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest


VALID_YAML = textwrap.dedent("""\
    - name: er4
      type: edgeos
      console_host: fake-digi
      console_port: 9
      description: "Fake demo device"
""")

DUMMY_ENV = {
    "IGOR_DIGI_PASSWORD": "integration-digi-dummy",
    "IGOR_DEVICE_USER": "integration-admin",
    "IGOR_DEVICE_PASSWORD": "integration-pass-dummy",
}


@pytest.fixture()
def loaded_inventory(tmp_path: Path):
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)
    p = tmp_path / "devices.yaml"
    p.write_text(VALID_YAML)
    devices_mod.load(p)
    return devices_mod


@pytest.fixture()
def server_mod(loaded_inventory):
    import importlib
    import igor.server as server
    importlib.reload(server)
    return server


class TestIntegration:
    def test_run_show_end_to_end_with_fake_console(self, server_mod):
        """Full path: server.run_show → allowlist → devices → serial (fake console)."""
        from igor.fake.console import spawn_fake_console, FULL_OUTPUT

        # Patch serial.run's spawn_fn default to use the fake console
        import igor.transports.serial as serial_mod

        original_run = serial_mod.run

        def run_with_fake(device, command):
            return original_run(device, command, spawn_fn=spawn_fake_console, session_timeout=1)

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run", side_effect=run_with_fake):
                result = server_mod.run_show("er4", "show interfaces")

        assert result["error"] is None, f"Unexpected error: {result['error']}"
        assert result["output"], "Expected non-empty output"
        # Raw device output from the fake console must be present
        assert "GigabitEthernet0/0" in result["output"], (
            f"Expected device output in result; got: {result['output']!r}"
        )
        assert "GigabitEthernet0/1" in result["output"]

    def test_integration_refusal_never_reaches_transport(self, server_mod):
        """A refused command returns a refusal without calling the transport."""
        import igor.transports.serial as serial_mod

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run") as mock_run:
                result = server_mod.run_show("er4", "configure")

        mock_run.assert_not_called()
        assert result["error"]
        assert "Refused" in result["error"]

    def test_integration_summary_present(self, server_mod):
        """Successful run_show includes a non-empty summary."""
        from igor.fake.console import spawn_fake_console
        import igor.transports.serial as serial_mod

        original_run = serial_mod.run

        def run_with_fake(device, command):
            return original_run(device, command, spawn_fn=spawn_fake_console, session_timeout=1)

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run", side_effect=run_with_fake):
                result = server_mod.run_show("er4", "show version")

        assert result["summary"], "Expected non-empty summary"

    def test_integration_credentials_not_in_output(self, server_mod):
        """Dummy credentials must not appear in the returned output."""
        from igor.fake.console import spawn_fake_console
        import igor.transports.serial as serial_mod

        original_run = serial_mod.run

        def run_with_fake(device, command):
            return original_run(device, command, spawn_fn=spawn_fake_console, session_timeout=1)

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with patch.object(serial_mod, "run", side_effect=run_with_fake):
                result = server_mod.run_show("er4", "show interfaces")

        for secret in DUMMY_ENV.values():
            assert secret not in result["output"], (
                f"Credential {secret!r} found in output"
            )


# ---------------------------------------------------------------------------
# Helpers shared by the fake-switch integration tests (tasks 9.1 and 9.2)
# ---------------------------------------------------------------------------

def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def fake_switch_server():
    """Start FakeSwitchServer on ephemeral ports; yield it; stop it."""
    from igor.fake.switch import FakeSwitchServer

    tcp_port = _free_tcp_port()
    udp_port = _free_udp_port()
    server = FakeSwitchServer(telnet_port=tcp_port, snmp_port=udp_port)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    time.sleep(0.15)
    yield server
    server.stop()
    thread.join(timeout=3)


def _make_fake_switch_server_mod(tmp_path, tcp_port, udp_port):
    """Load a fresh inventory pointing at the fake switch and reload server."""
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)

    yaml = textwrap.dedent(f"""\
        - name: fake-switch
          type: ios
          transport: telnet
          telnet_host: 127.0.0.1
          telnet_port: {tcp_port}
          snmp_host: 127.0.0.1
          snmp_port: {udp_port}
          description: "Ephemeral fake switch"
    """)
    p = tmp_path / "devices.yaml"
    p.write_text(yaml)
    devices_mod.load(p)

    import igor.server as server_mod
    importlib.reload(server_mod)
    return server_mod


TELNET_ENV = {
    "IGOR_TELNET_USER": "igor",
    "IGOR_TELNET_PASSWORD": "igor",
    "IGOR_SNMP_COMMUNITY": "public",
}


# ---------------------------------------------------------------------------
# Task 9.1: run_show("fake-switch", "show version") end-to-end via Telnet
# ---------------------------------------------------------------------------

class TestIntegrationTelnet:
    def test_run_show_via_fake_switch(self, fake_switch_server, tmp_path):
        """US-1 AC-5, US-3 AC-5: run_show through the full server→telnet path."""
        server_mod = _make_fake_switch_server_mod(
            tmp_path,
            fake_switch_server.telnet_port,
            fake_switch_server.snmp_port,
        )
        with patch.dict(os.environ, TELNET_ENV, clear=False):
            result = server_mod.run_show("fake-switch", "show version")

        assert result["error"] is None, f"Unexpected error: {result['error']}"
        assert "OLDSW-2950" in result["output"], (
            f"Expected OLDSW-2950 in output; got: {result['output']!r}"
        )

    def test_run_show_telnet_summary_present(self, fake_switch_server, tmp_path):
        """run_show via telnet returns a non-empty summary."""
        server_mod = _make_fake_switch_server_mod(
            tmp_path,
            fake_switch_server.telnet_port,
            fake_switch_server.snmp_port,
        )
        with patch.dict(os.environ, TELNET_ENV, clear=False):
            result = server_mod.run_show("fake-switch", "show version")

        assert result["summary"], "Expected non-empty summary"


# ---------------------------------------------------------------------------
# Task 9.2: snmp_get("fake-switch", "1.3.6.1.2.1.1.5.0") end-to-end
# ---------------------------------------------------------------------------

class TestIntegrationSnmp:
    def test_snmp_get_sys_name_via_fake_switch(self, fake_switch_server, tmp_path):
        """US-2 AC-3, US-6 AC-5: snmp_get through the full server→snmp path."""
        server_mod = _make_fake_switch_server_mod(
            tmp_path,
            fake_switch_server.telnet_port,
            fake_switch_server.snmp_port,
        )
        with patch.dict(os.environ, TELNET_ENV, clear=False):
            result = server_mod.snmp_get("fake-switch", "1.3.6.1.2.1.1.5.0")

        assert result["error"] is None, f"Unexpected error: {result['error']}"
        assert "OLDSW-2950" in result["output"], (
            f"Expected OLDSW-2950 in output; got: {result['output']!r}"
        )

    def test_snmp_get_summary_present(self, fake_switch_server, tmp_path):
        """snmp_get returns a non-empty summary on success."""
        server_mod = _make_fake_switch_server_mod(
            tmp_path,
            fake_switch_server.telnet_port,
            fake_switch_server.snmp_port,
        )
        with patch.dict(os.environ, TELNET_ENV, clear=False):
            result = server_mod.snmp_get("fake-switch", "1.3.6.1.2.1.1.5.0")

        assert result["summary"], "Expected non-empty summary"
