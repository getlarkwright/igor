"""Tests for src/igor/server.py.

Covers US-6 AC-1 through AC-5.
Tests call the server functions directly (not over stdio).
"""
from __future__ import annotations

import os
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from igor.errors import PortBusyError, SessionTimeoutError, UnknownDeviceError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

VALID_YAML = textwrap.dedent("""\
    - name: sw1
      type: ios
      console_host: 10.0.0.1
      console_port: 2
      description: "Test switch"
    - name: blocked
      type: ios
      console_host: 10.0.0.1
      console_port: 1
      description: "Blocked (port 1)"
""")


@pytest.fixture(autouse=True)
def fresh_devices(tmp_path: Path):
    """Load a fresh inventory for each test so module-level state doesn't bleed."""
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)

    p = tmp_path / "devices.yaml"
    p.write_text(VALID_YAML)
    devices_mod.load(p)
    yield devices_mod


@pytest.fixture
def server_fns(fresh_devices):
    """Import server functions after devices are loaded."""
    import importlib
    import igor.server as server_mod
    importlib.reload(server_mod)
    return server_mod


# ---------------------------------------------------------------------------
# US-6 AC-1 — list_devices returns inventory
# ---------------------------------------------------------------------------

class TestListDevices:
    def test_returns_non_port1_devices(self, server_fns):
        result = server_fns.list_devices()
        assert isinstance(result, list)
        names = [d["name"] for d in result]
        assert "sw1" in names

    def test_excludes_port1_devices(self, server_fns):
        result = server_fns.list_devices()
        names = [d["name"] for d in result]
        assert "blocked" not in names

    def test_result_contains_connection_details(self, server_fns):
        result = server_fns.list_devices()
        sw1 = next(d for d in result if d["name"] == "sw1")
        assert "console_host" in sw1
        assert "console_port" in sw1


# ---------------------------------------------------------------------------
# US-6 AC-2 — refused command short-circuits without touching transport
# ---------------------------------------------------------------------------

class TestRunShowRefused:
    def test_refused_command_returns_refusal(self, server_fns):
        result = server_fns.run_show("sw1", "configure")
        assert "Refused" in result["error"] or "Refused" in result.get("summary", "")

    def test_refused_command_no_transport_call(self, server_fns):
        with patch("igor.transports.serial.run") as mock_run:
            server_fns.run_show("sw1", "set interfaces eth0")
            mock_run.assert_not_called()

    def test_refused_output_is_empty(self, server_fns):
        result = server_fns.run_show("sw1", "reboot")
        assert result["output"] == ""


# ---------------------------------------------------------------------------
# US-2 AC-1 via server — unknown device returns error string
# ---------------------------------------------------------------------------

class TestRunShowUnknownDevice:
    def test_unknown_device_returns_error(self, server_fns):
        result = server_fns.run_show("nonexistent-device", "show version")
        assert result["error"]
        assert "nonexistent-device" in result["error"] or \
               "unknown" in result["error"].lower()

    def test_unknown_device_no_transport_call(self, server_fns):
        with patch("igor.transports.serial.run") as mock_run:
            server_fns.run_show("nonexistent-device", "show version")
            mock_run.assert_not_called()


# ---------------------------------------------------------------------------
# US-6 AC-3 — success returns output and summary
# ---------------------------------------------------------------------------

class TestRunShowSuccess:
    def test_success_returns_output_and_summary(self, server_fns):
        fake_output = "GigabitEthernet0/0 is up\n  Internet address is 192.0.2.1/24\n"
        with patch("igor.transports.serial.run", return_value=fake_output):
            result = server_fns.run_show("sw1", "show interfaces")
        assert result["output"] == fake_output
        assert result["summary"]  # non-empty
        assert result["error"] is None

    def test_success_result_has_expected_keys(self, server_fns):
        with patch("igor.transports.serial.run", return_value="ok\n"):
            result = server_fns.run_show("sw1", "show version")
        assert "output" in result
        assert "summary" in result
        assert "error" in result

    def test_raw_output_included_verbatim(self, server_fns):
        fake_output = "some raw\ndevice\noutput\n"
        with patch("igor.transports.serial.run", return_value=fake_output):
            result = server_fns.run_show("sw1", "show version")
        assert result["output"] == fake_output


# ---------------------------------------------------------------------------
# US-6 AC-4 — transport error populates error field, does not raise
# ---------------------------------------------------------------------------

class TestRunShowTransportErrors:
    def test_port_busy_error_in_result(self, server_fns):
        with patch(
            "igor.transports.serial.run",
            side_effect=PortBusyError("port busy: console port occupied"),
        ):
            result = server_fns.run_show("sw1", "show version")
        assert result["error"]
        assert "busy" in result["error"].lower() or "port" in result["error"].lower()
        assert result["output"] == ""

    def test_timeout_error_in_result(self, server_fns):
        with patch(
            "igor.transports.serial.run",
            side_effect=SessionTimeoutError("Timeout waiting for op-mode prompt"),
        ):
            result = server_fns.run_show("sw1", "show version")
        assert result["error"]
        assert result["output"] == ""

    def test_transport_error_does_not_raise(self, server_fns):
        with patch(
            "igor.transports.serial.run",
            side_effect=PortBusyError("port busy"),
        ):
            # Must not raise — error goes in result dict
            result = server_fns.run_show("sw1", "show version")
        assert isinstance(result, dict)

    def test_unhandled_transport_error_does_not_raise(self, server_fns):
        """Even unexpected exceptions should be caught and returned gracefully."""
        with patch(
            "igor.transports.serial.run",
            side_effect=RuntimeError("Unexpected internal error"),
        ):
            result = server_fns.run_show("sw1", "show version")
        assert isinstance(result, dict)
        assert result["error"]


# ---------------------------------------------------------------------------
# US-6 AC-3 through AC-5 — snmp_get and snmp_walk tools (Tasks 8.1-8.2)
# ---------------------------------------------------------------------------

SNMP_DEVICE_YAML = textwrap.dedent("""\
    - name: snmp-sw
      type: ios
      transport: telnet
      telnet_host: 127.0.0.1
      telnet_port: 2323
      snmp_host: 127.0.0.1
      snmp_port: 1161
      description: "SNMP test switch"
    - name: blocked
      type: ios
      console_host: 10.0.0.1
      console_port: 1
      description: "Blocked (port 1)"
""")


@pytest.fixture
def snmp_server_fns(tmp_path: Path):
    """Load an inventory with an SNMP-capable device and reload server."""
    import importlib
    import igor.devices as devices_mod
    importlib.reload(devices_mod)
    p = tmp_path / "snmp_devices.yaml"
    p.write_text(SNMP_DEVICE_YAML)
    devices_mod.load(p)
    import igor.server as server_mod
    importlib.reload(server_mod)
    return server_mod


class TestSnmpGetTool:
    def test_snmp_get_success_returns_output_and_summary(self, snmp_server_fns):
        """US-6 AC-5: snmp_get success returns {output, summary, error:null}."""
        fake_output = "1.3.6.1.2.1.1.5.0 = OctetString: OLDSW-2950"
        with patch("igor.transports.snmp.get", return_value=fake_output):
            result = snmp_server_fns.snmp_get("snmp-sw", "1.3.6.1.2.1.1.5.0")
        assert result["error"] is None
        assert result["output"] == fake_output
        assert result["summary"]

    def test_snmp_get_result_has_expected_keys(self, snmp_server_fns):
        with patch("igor.transports.snmp.get", return_value="1.3.6.1.2.1.1.5.0 = str: X"):
            result = snmp_server_fns.snmp_get("snmp-sw", "1.3.6.1.2.1.1.5.0")
        assert "output" in result
        assert "summary" in result
        assert "error" in result

    def test_snmp_get_unknown_device_returns_error(self, snmp_server_fns):
        """US-6 AC-3: unknown device → error field populated, no SNMP packet."""
        with patch("igor.transports.snmp.get") as mock_get:
            result = snmp_server_fns.snmp_get("nonexistent", "1.3.6.1.2.1.1.5.0")
        assert result["error"]
        mock_get.assert_not_called()

    def test_snmp_get_transport_error_in_result(self, snmp_server_fns):
        """US-6 AC-4: IgorError from transport → error field, no raise."""
        from igor.errors import SnmpError
        with patch("igor.transports.snmp.get",
                   side_effect=SnmpError("SNMP timeout on 127.0.0.1")):
            result = snmp_server_fns.snmp_get("snmp-sw", "1.3.6.1.2.1.1.5.0")
        assert result["error"]
        assert "timeout" in result["error"].lower() or "snmp" in result["error"].lower()
        assert result["output"] == ""

    def test_snmp_get_does_not_raise_on_error(self, snmp_server_fns):
        """US-6 AC-4: errors are caught and returned, never raised."""
        from igor.errors import SnmpError
        with patch("igor.transports.snmp.get", side_effect=SnmpError("bad")):
            result = snmp_server_fns.snmp_get("snmp-sw", "1.3.6.1.2.1.1.5.0")
        assert isinstance(result, dict)


class TestSnmpWalkTool:
    def test_snmp_walk_success_returns_output_and_summary(self, snmp_server_fns):
        """US-6 AC-5: snmp_walk success returns {output, summary, error:null}."""
        fake_output = "1.3.6.1.2.1.2.2.1.2.1 = str: Fa0/1\n1.3.6.1.2.1.2.2.1.2.2 = str: Fa0/2\n"
        with patch("igor.transports.snmp.walk", return_value=fake_output):
            result = snmp_server_fns.snmp_walk("snmp-sw", "1.3.6.1.2.1.2.2.1.2")
        assert result["error"] is None
        assert result["output"] == fake_output
        assert result["summary"]

    def test_snmp_walk_with_explicit_row_limit(self, snmp_server_fns):
        """US-6 AC-2: snmp_walk passes row_limit to snmp.walk."""
        with patch("igor.transports.snmp.walk", return_value="row\n") as mock_walk:
            snmp_server_fns.snmp_walk("snmp-sw", "1.3.6.1.2.1.2.2.1.2", row_limit=5)
        mock_walk.assert_called_once()
        _, kwargs = mock_walk.call_args
        assert kwargs.get("row_limit") == 5

    def test_snmp_walk_unknown_device_returns_error(self, snmp_server_fns):
        """US-6 AC-3: unknown device → error field populated, no SNMP packet."""
        with patch("igor.transports.snmp.walk") as mock_walk:
            result = snmp_server_fns.snmp_walk("nonexistent", "1.3.6.1.2.1.2.2.1.2")
        assert result["error"]
        mock_walk.assert_not_called()

    def test_snmp_walk_transport_error_in_result(self, snmp_server_fns):
        """US-6 AC-4: IgorError from transport → error field, no raise."""
        from igor.errors import SnmpError
        with patch("igor.transports.snmp.walk",
                   side_effect=SnmpError("SNMP timeout")):
            result = snmp_server_fns.snmp_walk("snmp-sw", "1.3.6.1.2.1.2.2.1.2")
        assert result["error"]
        assert result["output"] == ""

    def test_snmp_walk_default_row_limit_is_100(self, snmp_server_fns):
        """US-6 AC-2: default row_limit is 100."""
        with patch("igor.transports.snmp.walk", return_value="data\n") as mock_walk:
            snmp_server_fns.snmp_walk("snmp-sw", "1.3.6.1.2.1.2.2.1.2")
        _, kwargs = mock_walk.call_args
        assert kwargs.get("row_limit", 100) == 100
