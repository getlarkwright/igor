"""Tests for transport dispatch in server.py.

Proves that run_show selects the right transport based on device.transport,
and returns an error for unknown transport values.

Covers US-5 AC-4, AC-5, AC-6 and US-8 AC-8.
"""
from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Shared inventory fixtures
# ---------------------------------------------------------------------------

SERIAL_DEVICE_YAML = textwrap.dedent("""\
    - name: sw1
      type: ios
      transport: serial
      console_host: 10.0.0.1
      console_port: 2
      description: "Serial switch"
""")

TELNET_DEVICE_YAML = textwrap.dedent("""\
    - name: fake-sw
      type: ios
      transport: telnet
      telnet_host: 127.0.0.1
      telnet_port: 2323
      description: "Telnet switch"
""")

UNKNOWN_TRANSPORT_YAML = textwrap.dedent("""\
    - name: mystery
      type: ios
      transport: ssh
      console_host: 10.0.0.1
      console_port: 3
      description: "Unknown transport device"
""")


@pytest.fixture
def serial_inventory(tmp_path: Path):
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)
    p = tmp_path / "devices.yaml"
    p.write_text(SERIAL_DEVICE_YAML)
    devices_mod.load(p)
    return devices_mod


@pytest.fixture
def telnet_inventory(tmp_path: Path):
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)
    p = tmp_path / "devices.yaml"
    p.write_text(TELNET_DEVICE_YAML)
    devices_mod.load(p)
    return devices_mod


@pytest.fixture
def unknown_transport_inventory(tmp_path: Path):
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)
    p = tmp_path / "devices.yaml"
    p.write_text(UNKNOWN_TRANSPORT_YAML)
    devices_mod.load(p)
    return devices_mod


# ---------------------------------------------------------------------------
# US-5 AC-4: serial transport dispatches to serial.run
# ---------------------------------------------------------------------------

class TestSerialDispatch:
    def test_serial_transport_calls_serial_run(self, serial_inventory):
        """US-5 AC-4: run_show on transport==serial calls serial.run."""
        import importlib
        import igor.server as server_mod
        importlib.reload(server_mod)

        fake_output = "GigabitEthernet0/0 is up\n"
        with patch("igor.transports.serial.run", return_value=fake_output) as mock_serial:
            with patch("igor.transports.telnet.run") as mock_telnet:
                result = server_mod.run_show("sw1", "show version")

        mock_serial.assert_called_once()
        mock_telnet.assert_not_called()
        assert result["error"] is None
        assert result["output"] == fake_output

    def test_serial_transport_does_not_call_telnet(self, serial_inventory):
        """Telnet transport must not be invoked for serial devices."""
        import importlib
        import igor.server as server_mod
        importlib.reload(server_mod)

        with patch("igor.transports.serial.run", return_value="ok\n"):
            with patch("igor.transports.telnet.run") as mock_telnet:
                server_mod.run_show("sw1", "show version")

        mock_telnet.assert_not_called()


# ---------------------------------------------------------------------------
# US-5 AC-5: telnet transport dispatches to telnet.run
# ---------------------------------------------------------------------------

class TestTelnetDispatch:
    def test_telnet_transport_calls_telnet_run(self, telnet_inventory):
        """US-5 AC-5: run_show on transport==telnet calls telnet.run."""
        import importlib
        import igor.server as server_mod
        importlib.reload(server_mod)

        fake_output = "OLDSW-2950 uptime is 3 years\n"
        with patch("igor.transports.telnet.run", return_value=fake_output) as mock_telnet:
            with patch("igor.transports.serial.run") as mock_serial:
                result = server_mod.run_show("fake-sw", "show version")

        mock_telnet.assert_called_once()
        mock_serial.assert_not_called()
        assert result["error"] is None
        assert result["output"] == fake_output

    def test_telnet_transport_does_not_call_serial(self, telnet_inventory):
        """Serial transport must not be invoked for telnet devices."""
        import importlib
        import igor.server as server_mod
        importlib.reload(server_mod)

        with patch("igor.transports.telnet.run", return_value="ok\n"):
            with patch("igor.transports.serial.run") as mock_serial:
                server_mod.run_show("fake-sw", "show version")

        mock_serial.assert_not_called()


# ---------------------------------------------------------------------------
# US-5 AC-6: unknown transport returns error
# ---------------------------------------------------------------------------

class TestUnknownTransportDispatch:
    def test_unknown_transport_returns_error(self, unknown_transport_inventory):
        """US-5 AC-6: unknown transport value → error dict naming the transport."""
        import importlib
        import igor.server as server_mod
        importlib.reload(server_mod)

        result = server_mod.run_show("mystery", "show version")

        assert result["error"], "Expected non-empty error for unknown transport"
        assert "ssh" in result["error"].lower() or "unknown" in result["error"].lower()

    def test_unknown_transport_does_not_call_any_transport(self, unknown_transport_inventory):
        """No transport should be called when the transport is unknown."""
        import importlib
        import igor.server as server_mod
        importlib.reload(server_mod)

        with patch("igor.transports.serial.run") as mock_serial:
            with patch("igor.transports.telnet.run") as mock_telnet:
                result = server_mod.run_show("mystery", "show version")

        mock_serial.assert_not_called()
        mock_telnet.assert_not_called()

    def test_unknown_transport_output_is_empty(self, unknown_transport_inventory):
        import importlib
        import igor.server as server_mod
        importlib.reload(server_mod)

        result = server_mod.run_show("mystery", "show version")
        assert result["output"] == ""
