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
