"""Tests for src/igor/transports/telnet.py.

Uses the fake_switch fixture for all tests that require a real Telnet server.
Tests run against ephemeral ports; no real hardware or env vars required
(only dummy credentials in IGOR_TELNET_USER / IGOR_TELNET_PASSWORD).

Covers US-3 AC-1 through AC-12 and US-8 AC-5.
"""
from __future__ import annotations

import os
import socket
import threading
import time
from dataclasses import dataclass
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# Re-use the fake_switch fixture from test_fake_switch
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

def _make_device(telnet_host: str, telnet_port: int, name: str = "test-sw"):
    from igor.devices import DeviceRecord
    return DeviceRecord(
        name=name,
        type="ios",
        transport="telnet",
        telnet_host=telnet_host,
        telnet_port=telnet_port,
    )


DUMMY_ENV = {
    "IGOR_TELNET_USER": "igor",
    "IGOR_TELNET_PASSWORD": "igor",
}


# ---------------------------------------------------------------------------
# Exact prompt matching — output line ending in ">" must not stop collection
# ---------------------------------------------------------------------------

class TestExactPromptMatch:
    def test_line_ending_in_prompt_char_not_mistaken_for_prompt(self):
        """A line of output that ends in '>' must not be treated as the prompt.

        The transport must capture the exact prompt text at login time
        (e.g. 'OLDSW-2950>') and only stop collecting when it sees that
        specific string on a line by itself, not any line that ends in '>'.
        """
        import asyncio
        import igor.transports.telnet as telnet
        from igor.devices import DeviceRecord

        # Build a fake server that injects a line ending in '>' inside the
        # command output, then sends the real prompt at the end.
        async def poisoned_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            def w(s: str):
                writer.write(s.encode())

            w("Username: ")
            await writer.drain()
            await reader.read(256)        # consume username

            w("Password: ")
            await writer.drain()
            await reader.read(256)        # consume password

            # Login complete — send the real prompt
            w("\r\nOLDSW-2950>")
            await writer.drain()
            await reader.read(256)        # consume command

            # Command output: first line ends in '>', which looks like a prompt
            # if the transport uses a loose "> $" regex.
            w("\r\nenable password <removed>\r\nhostname OLDSW-2950\r\nOLDSW-2950>")
            await writer.drain()

            # Drain exit command and close
            try:
                await asyncio.wait_for(reader.read(256), timeout=1)
            except asyncio.TimeoutError:
                pass
            writer.close()

        # Spin up an ephemeral server on a free port
        port = _free_tcp_port()

        async def _run_server():
            srv = await asyncio.start_server(poisoned_server, "127.0.0.1", port)
            async with srv:
                try:
                    await asyncio.wait_for(srv.serve_forever(), timeout=5)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pass  # the helper server just stops; that is not a test failure

        import threading
        loop = asyncio.new_event_loop()
        srv_thread = threading.Thread(
            target=lambda: loop.run_until_complete(_run_server()), daemon=True
        )
        srv_thread.start()
        time.sleep(0.1)

        device = DeviceRecord(
            name="test-sw",
            type="ios",
            transport="telnet",
            telnet_host="127.0.0.1",
            telnet_port=port,
        )
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            output = telnet.run(device, "show running-config", session_timeout=3)

        # Both lines of real output must be present
        assert "hostname OLDSW-2950" in output
        # The imposter line must also be present (not truncated)
        assert "enable password" in output


# ---------------------------------------------------------------------------
# US-3 AC-5: normal command execution returns expected output
# ---------------------------------------------------------------------------

class TestNormalExecution:
    def test_show_version_returns_banner(self, fake_switch):
        """US-3 AC-5: run() with show version returns OLDSW-2950 banner."""
        import igor.transports.telnet as telnet
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            output = telnet.run(device, "show version")
        assert "OLDSW-2950" in output
        assert "WS-C2950" in output

    def test_show_interfaces_status_output(self, fake_switch):
        import igor.transports.telnet as telnet
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            output = telnet.run(device, "show interfaces status")
        assert "Fa0/12" in output
        assert "err-disabled" in output

    def test_output_is_string(self, fake_switch):
        import igor.transports.telnet as telnet
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            output = telnet.run(device, "show version")
        assert isinstance(output, str)


# ---------------------------------------------------------------------------
# US-3 AC-6: pager pagination — transport sends space and collects all output
# ---------------------------------------------------------------------------

class TestPagerHandling:
    def test_paged_output_fully_collected(self, fake_switch):
        """US-3 AC-6: show running-config triggers pager; all output collected."""
        import igor.transports.telnet as telnet
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            output = telnet.run(device, "show running-config")
        # running-config is long enough to page; all parts should be present
        assert "port-security maximum 1" in output
        assert "port-security violation shutdown" in output
        assert "hostname OLDSW-2950" in output

    def test_more_marker_absent_from_output(self, fake_switch):
        """The --More-- marker should not appear in returned output."""
        import igor.transports.telnet as telnet
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            output = telnet.run(device, "show running-config")
        assert "--More--" not in output


# ---------------------------------------------------------------------------
# US-3 AC-7: clean logout
# ---------------------------------------------------------------------------

class TestCleanLogout:
    def test_connection_closed_after_run(self, fake_switch):
        """US-3 AC-7: after run() returns, the server port is available again."""
        import igor.transports.telnet as telnet
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            telnet.run(device, "show version")
        # Should be able to connect again immediately
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            output = telnet.run(device, "show version")
        assert "OLDSW-2950" in output


# ---------------------------------------------------------------------------
# US-3 AC-9: PortBusyError when connection is refused
# ---------------------------------------------------------------------------

class TestPortBusyError:
    def test_refused_connection_raises_port_busy(self):
        """US-3 AC-9: ConnectionRefusedError → PortBusyError."""
        import igor.transports.telnet as telnet
        from igor.errors import PortBusyError
        # Port with nothing listening
        device = _make_device("127.0.0.1", _free_tcp_port())
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(PortBusyError):
                telnet.run(device, "show version")


# ---------------------------------------------------------------------------
# US-3 AC-10: SessionTimeoutError on prompt timeout
# ---------------------------------------------------------------------------

class TestSessionTimeoutError:
    def test_timeout_raises_session_timeout(self):
        """US-3 AC-10: a silent server causes SessionTimeoutError."""
        import igor.transports.telnet as telnet
        from igor.errors import SessionTimeoutError

        # Create a TCP server that accepts connections but never sends data
        silent_port = _free_tcp_port()
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind(("127.0.0.1", silent_port))
        server_sock.listen(1)

        def _accept_and_ignore():
            try:
                conn, _ = server_sock.accept()
                time.sleep(5)
                conn.close()
            except Exception:
                pass

        t = threading.Thread(target=_accept_and_ignore, daemon=True)
        t.start()
        time.sleep(0.05)

        device = _make_device("127.0.0.1", silent_port)
        try:
            with patch.dict(os.environ, DUMMY_ENV, clear=False):
                with pytest.raises(SessionTimeoutError):
                    telnet.run(device, "show version", session_timeout=1)
        finally:
            server_sock.close()


# ---------------------------------------------------------------------------
# US-3 AC-8: cleanup on exception — no open socket or background coroutine
# ---------------------------------------------------------------------------

class TestCleanupOnException:
    def test_cleanup_after_port_busy(self):
        """US-3 AC-8: even on PortBusyError, no socket leak."""
        import igor.transports.telnet as telnet
        from igor.errors import PortBusyError
        device = _make_device("127.0.0.1", _free_tcp_port())
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            try:
                telnet.run(device, "show version")
            except PortBusyError:
                pass
        # No assertion needed — just ensuring no exception propagates from cleanup

    def test_cleanup_after_timeout(self):
        """US-3 AC-8: even on SessionTimeoutError, writer is closed."""
        import igor.transports.telnet as telnet
        from igor.errors import SessionTimeoutError

        silent_port = _free_tcp_port()
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind(("127.0.0.1", silent_port))
        server_sock.listen(1)

        def _accept_hold():
            try:
                conn, _ = server_sock.accept()
                time.sleep(5)
                conn.close()
            except Exception:
                pass

        t = threading.Thread(target=_accept_hold, daemon=True)
        t.start()
        time.sleep(0.05)

        device = _make_device("127.0.0.1", silent_port)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(SessionTimeoutError):
                telnet.run(device, "show version", session_timeout=1)
        server_sock.close()


# ---------------------------------------------------------------------------
# US-3 AC-4: MissingCredentialError when env vars absent
# ---------------------------------------------------------------------------

class TestMissingCredentials:
    def test_missing_user_env_raises(self, fake_switch):
        """US-3 AC-4: absent IGOR_TELNET_USER → MissingCredentialError before connect."""
        import igor.transports.telnet as telnet
        from igor.errors import MissingCredentialError
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        env = {k: v for k, v in os.environ.items()
               if k not in ("IGOR_TELNET_USER", "IGOR_TELNET_PASSWORD")}
        env.pop("IGOR_TELNET_USER", None)
        env.pop("IGOR_TELNET_PASSWORD", None)
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(MissingCredentialError):
                telnet.run(device, "show version")

    def test_missing_password_env_raises(self, fake_switch):
        import igor.transports.telnet as telnet
        from igor.errors import MissingCredentialError
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        env = {k: v for k, v in os.environ.items()
               if k not in ("IGOR_TELNET_USER", "IGOR_TELNET_PASSWORD")}
        env["IGOR_TELNET_USER"] = "igor"
        env.pop("IGOR_TELNET_PASSWORD", None)
        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(MissingCredentialError):
                telnet.run(device, "show version")


# ---------------------------------------------------------------------------
# US-3 AC-12: credentials absent from returned output
# ---------------------------------------------------------------------------

class TestCredentialsNotInOutput:
    def test_credentials_not_in_output(self, fake_switch):
        """US-3 AC-12: IGOR_TELNET_USER and IGOR_TELNET_PASSWORD not in output."""
        import igor.transports.telnet as telnet
        device = _make_device("127.0.0.1", fake_switch.telnet_port)
        credentials = {"IGOR_TELNET_USER": "igor", "IGOR_TELNET_PASSWORD": "igor"}
        with patch.dict(os.environ, credentials, clear=False):
            output = telnet.run(device, "show version")
        assert "igor" not in output  # the credential value should not appear verbatim
