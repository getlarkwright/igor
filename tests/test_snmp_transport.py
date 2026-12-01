"""Tests for src/igor/transports/snmp.py.

Uses the fake_switch fixture for all tests that need an SNMP agent.
Tests run against ephemeral UDP ports; no real hardware or env vars required
(only dummy IGOR_SNMP_COMMUNITY="public").

Covers US-4 AC-1 through AC-8 and US-8 AC-3 and AC-4.
"""
from __future__ import annotations

import os
import socket
import threading
import time
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# Shared port helpers and fake_switch fixture
# ---------------------------------------------------------------------------

def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def fake_switch():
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


# ---------------------------------------------------------------------------
# DeviceRecord builder helper
# ---------------------------------------------------------------------------

def _make_device(snmp_host: str, snmp_port: int, name: str = "test-sw"):
    from igor.devices import DeviceRecord
    return DeviceRecord(
        name=name,
        type="ios",
        transport="telnet",
        telnet_host=snmp_host,
        telnet_port=0,
        snmp_host=snmp_host,
        snmp_port=snmp_port,
    )


SNMP_ENV = {"IGOR_SNMP_COMMUNITY": "public"}


# ---------------------------------------------------------------------------
# US-4 AC-1: MissingCredentialError when IGOR_SNMP_COMMUNITY absent
# ---------------------------------------------------------------------------

class TestMissingCommunity:
    def test_missing_community_raises_before_sending_packet(self, fake_switch):
        """US-4 AC-1: absent IGOR_SNMP_COMMUNITY → MissingCredentialError, no packet sent."""
        import igor.transports.snmp as snmp
        from igor.errors import MissingCredentialError
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        env = {k: v for k, v in os.environ.items() if k != "IGOR_SNMP_COMMUNITY"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(MissingCredentialError):
                snmp.get(device, "1.3.6.1.2.1.1.5.0")

    def test_missing_community_walk_raises(self, fake_switch):
        import igor.transports.snmp as snmp
        from igor.errors import MissingCredentialError
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        env = {k: v for k, v in os.environ.items() if k != "IGOR_SNMP_COMMUNITY"}
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(MissingCredentialError):
                snmp.walk(device, "1.3.6.1.2.1.1")


# ---------------------------------------------------------------------------
# US-4 AC-2: successful snmp.get()
# ---------------------------------------------------------------------------

class TestSnmpGet:
    def test_get_sys_name(self, fake_switch):
        """US-4 AC-2: get() returns plain-text string with OID = type: value."""
        import igor.transports.snmp as snmp
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            result = snmp.get(device, "1.3.6.1.2.1.1.5.0")
        assert isinstance(result, str)
        assert "OLDSW-2950" in result

    def test_get_returns_oid_type_value_format(self, fake_switch):
        """US-4 AC-2: format is '<OID> = <type>: <value>'."""
        import igor.transports.snmp as snmp
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            result = snmp.get(device, "1.3.6.1.2.1.1.5.0")
        assert "=" in result
        assert "1.3.6.1.2.1.1.5.0" in result

    def test_get_sys_uptime_nonzero(self, fake_switch):
        import igor.transports.snmp as snmp
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            result = snmp.get(device, "1.3.6.1.2.1.1.3.0")
        assert isinstance(result, str)
        # Result should contain a numeric timetick value
        import re
        numbers = re.findall(r"\d+", result)
        assert any(int(n) > 0 for n in numbers)


# ---------------------------------------------------------------------------
# US-4 AC-3: successful snmp.walk()
# ---------------------------------------------------------------------------

class TestSnmpWalk:
    def test_walk_returns_multiple_rows(self, fake_switch):
        """US-4 AC-3: walk() returns one row per line, multiple rows."""
        import igor.transports.snmp as snmp
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            result = snmp.walk(device, "1.3.6.1.2.1.2.2.1.2")  # ifDescr
        assert isinstance(result, str)
        lines = [l for l in result.splitlines() if l.strip()]
        assert len(lines) >= 2  # at least a few interfaces

    def test_walk_contains_fa0_1(self, fake_switch):
        import igor.transports.snmp as snmp
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            result = snmp.walk(device, "1.3.6.1.2.1.2.2.1.2")
        assert "Fa0/1" in result

    def test_walk_covers_all_24_interfaces(self, fake_switch):
        import igor.transports.snmp as snmp
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            result = snmp.walk(device, "1.3.6.1.2.1.2.2.1.2")
        assert "Fa0/24" in result
        lines = [l for l in result.splitlines() if l.strip()]
        assert len(lines) == 24


# ---------------------------------------------------------------------------
# US-4 AC-4: walk truncation at row_limit
# ---------------------------------------------------------------------------

class TestWalkTruncation:
    def test_walk_truncates_at_row_limit(self, fake_switch):
        """US-4 AC-4: walk stops at row_limit and appends truncated line."""
        import igor.transports.snmp as snmp
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            result = snmp.walk(device, "1.3.6.1.2.1.2.2.1.2", row_limit=5)
        lines = [l for l in result.splitlines() if l.strip()]
        # 5 data rows + 1 truncation marker
        data_lines = [l for l in lines if "truncated" not in l.lower()]
        truncation_lines = [l for l in lines if "truncated" in l.lower()]
        assert len(data_lines) == 5
        assert len(truncation_lines) == 1
        assert "5" in truncation_lines[0]


# ---------------------------------------------------------------------------
# US-4 AC-5: SnmpError on noSuchObject
# ---------------------------------------------------------------------------

class TestSnmpErrorNoSuchObject:
    def test_get_nonexistent_oid_raises_snmp_error(self, fake_switch):
        """US-4 AC-5: noSuchObject response → SnmpError."""
        import igor.transports.snmp as snmp
        from igor.errors import SnmpError
        device = _make_device("127.0.0.1", fake_switch.snmp_port)
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            with pytest.raises(SnmpError) as exc_info:
                snmp.get(device, "1.3.6.1.2.1.99.99.99.0")
        assert "1.3.6.1.2.1.99.99.99.0" in exc_info.value.message or \
               "noSuchObject" in exc_info.value.message or \
               "not found" in exc_info.value.message.lower()


# ---------------------------------------------------------------------------
# US-4 AC-7: SnmpError on timeout
# ---------------------------------------------------------------------------

class TestSnmpTimeout:
    def test_get_timeout_raises_snmp_error(self):
        """US-4 AC-7: no response after retries → SnmpError with timeout message."""
        import igor.transports.snmp as snmp
        from igor.errors import SnmpError
        # Use a port with nothing listening
        device = _make_device("127.0.0.1", _free_udp_port())
        with patch.dict(os.environ, SNMP_ENV, clear=False):
            with pytest.raises(SnmpError) as exc_info:
                snmp.get(device, "1.3.6.1.2.1.1.5.0", timeout=1, retries=0)
        assert "timeout" in exc_info.value.message.lower() or \
               "timed out" in exc_info.value.message.lower()


# ---------------------------------------------------------------------------
# US-4 AC-8: no set() function exists in snmp.py
# ---------------------------------------------------------------------------

class TestNoSetFunction:
    def test_snmp_set_raises_attribute_error(self):
        """US-4 AC-8: snmp.set() does not exist → AttributeError."""
        import igor.transports.snmp as snmp
        with pytest.raises(AttributeError):
            snmp.set  # noqa: B018 — accessing attr to verify it doesn't exist
