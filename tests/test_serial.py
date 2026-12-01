"""Tests for src/igor/transports/serial.py.

Uses the fake console from igor.fake.console as the fixture (no real hardware).
Covers US-4 AC-1 through AC-8, US-3 AC-5 through AC-7, US-5 AC-1 and AC-2.
"""
from __future__ import annotations

import os
import re
import textwrap
from unittest.mock import MagicMock, patch

import pexpect
import pytest

from igor.devices import DeviceRecord
from igor.errors import MissingCredentialError, PortBusyError, SessionTimeoutError
from igor.fake.console import (
    FULL_OUTPUT,
    PAGE1,
    PAGE2,
    spawn_fake_console,
)
from igor.transports.serial import run, _build_ssh_cmd

# ---------------------------------------------------------------------------
# Shared fixture device record
# ---------------------------------------------------------------------------

FAKE_DEVICE = DeviceRecord(
    name="er4",
    type="edgeos",
    console_host="fake-digi",
    console_port=9,
    description="Test device",
)

DUMMY_ENV = {
    "IGOR_DIGI_PASSWORD": "digi-dummy",
    "IGOR_DEVICE_USER": "admin-dummy",
    "IGOR_DEVICE_PASSWORD": "pass-dummy",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _run_with_fake(command: str = "show interfaces", device: DeviceRecord = FAKE_DEVICE, **extra_env) -> str:
    """Run a command through the serial transport using the fake console."""
    env = {**DUMMY_ENV, **extra_env}
    with patch.dict(os.environ, env, clear=False):
        return run(device, command, spawn_fn=spawn_fake_console, session_timeout=1)


# ---------------------------------------------------------------------------
# Exact prompt matching — output line ending in "$" must not stop collection
# ---------------------------------------------------------------------------

class TestExactPromptMatchSerial:
    def test_line_ending_in_dollar_not_mistaken_for_prompt(self):
        """A line of output ending in '$' must not terminate collection early.

        The transport captures the exact prompt at login time (e.g. "$ ") and
        must only stop collecting when that full string appears on a line by
        itself, not when any line of output happens to end in '$'.
        """
        import sys
        import os as _os
        from pathlib import Path

        # Write a custom fake console script that emits a poisoned output line
        # (ending in "$") before the real prompt.
        FAKE_SCRIPT = r"""
import os, sys, tty, termios

DIGI_PW = "password: "
LOGIN = "login: "
DEVICE_PW = "Password: "
OP_PROMPT = "$ "

out = os.fdopen(sys.stdout.fileno(), "wb", buffering=0)
inp = os.fdopen(sys.stdin.fileno(), "rb", buffering=0)

old_attrs = None
try:
    old_attrs = termios.tcgetattr(sys.stdin.fileno())
    tty.setcbreak(sys.stdin.fileno())
except termios.error:
    pass

def send(s):
    out.write(s.encode()); out.flush()

def recv_line():
    buf = b""
    while True:
        ch = inp.read(1)
        if not ch or ch in (b"\n", b"\r"):
            return buf.decode(errors="replace").strip()
        buf += ch

try:
    send(DIGI_PW); recv_line()
    send("\r\n" + LOGIN); recv_line()
    send(DEVICE_PW); recv_line()
    send("\r\n" + OP_PROMPT); cmd = recv_line()
    # Emit a line that ends in "$" (looks like a prompt if regex is loose),
    # then more content, then the real prompt.
    send("\r\nset variable=$value\r\nhostname er4\r\n" + OP_PROMPT)
    recv_line()  # consume exit
    send("\r\n" + LOGIN)
finally:
    if old_attrs is not None:
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old_attrs)
        except termios.error:
            pass
"""

        def poisoned_spawn(_cmd, *args, **kwargs):
            import pexpect
            from pathlib import Path
            src_dir = str(Path(__file__).parents[1] / "src")
            env = _os.environ.copy()
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{src_dir}:{existing}" if existing else src_dir
            return pexpect.spawn(
                sys.executable,
                ["-c", FAKE_SCRIPT],
                encoding="utf-8",
                timeout=5,
                env=env,
            )

        import os
        from unittest.mock import patch
        from igor.devices import DeviceRecord
        from igor.transports.serial import run

        device = DeviceRecord(
            name="er4",
            type="edgeos",
            console_host="fake-digi",
            console_port=9,
            description="Test device",
        )
        env = {
            "IGOR_DIGI_PASSWORD": "d",
            "IGOR_DEVICE_USER": "u",
            "IGOR_DEVICE_PASSWORD": "p",
        }
        with patch.dict(os.environ, env, clear=False):
            output = run(device, "show interfaces", spawn_fn=poisoned_spawn, session_timeout=5)

        # Both lines must be present — the "$" line must not have cut off "hostname er4"
        assert "hostname er4" in output
        assert "set variable=" in output


# ---------------------------------------------------------------------------
# US-4 AC-1 — normal command execution
# ---------------------------------------------------------------------------

class TestNormalExecution:
    def test_returns_output(self):
        output = _run_with_fake("show interfaces")
        # Should contain content from both pages
        assert "GigabitEthernet0/0" in output
        assert "GigabitEthernet0/1" in output

    def test_output_is_string(self):
        output = _run_with_fake("show version")
        assert isinstance(output, str)

    def test_output_not_empty(self):
        output = _run_with_fake("show route")
        assert output.strip()


# ---------------------------------------------------------------------------
# US-4 AC-2 — pager consumed correctly
# ---------------------------------------------------------------------------

class TestPagerHandling:
    def test_no_more_prompt_absent_from_output(self):
        output = _run_with_fake("show interfaces")
        assert "--More--" not in output

    def test_both_pages_present(self):
        output = _run_with_fake("show interfaces")
        assert "192.0.2.1" in output  # from page 1
        assert "192.0.2.2" in output  # from page 2


# ---------------------------------------------------------------------------
# US-4 AC-3 through AC-5 — clean logout
# ---------------------------------------------------------------------------

class TestCleanLogout:
    def test_session_closes_normally(self):
        # run() should return without raising — session was closed
        output = _run_with_fake("show version")
        assert output is not None

    def test_child_not_running_after_session(self):
        """After run() completes, the pexpect child should not be alive."""
        spawned: list = []

        def capturing_spawn(cmd, *args, **kwargs):
            child = spawn_fake_console(cmd, *args, **kwargs)
            spawned.append(child)
            return child

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            run(FAKE_DEVICE, "show version", spawn_fn=capturing_spawn, session_timeout=1)

        assert spawned, "spawn was never called"
        child = spawned[0]
        # Child should be closed (isalive() == False) after run() returns
        assert not child.isalive(), "pexpect child still running after run()"


# ---------------------------------------------------------------------------
# TCP port computation — ports ≥ 10 must not collapse digits (e.g. 70010, not
# the broken f"700{port}" which produces the five-character string "70010").
# ---------------------------------------------------------------------------

class TestTCPPortComputation:
    def _port_from_cmd(self, console_port: int) -> str:
        """Return the -p argument that _build_ssh_cmd produces."""
        device = DeviceRecord(
            name="test",
            type="edgeos",
            console_host="digi",
            console_port=console_port,
            description="",
        )
        cmd = _build_ssh_cmd(device)
        # cmd is "ssh ... -p <port> <host>"
        parts = cmd.split()
        p_idx = parts.index("-p")
        return parts[p_idx + 1]

    def test_port_10_is_7010(self):
        assert self._port_from_cmd(10) == "7010"

    def test_port_32_is_7032(self):
        assert self._port_from_cmd(32) == "7032"

    def test_port_9_is_7009(self):
        # Regression: single-digit ports still work.
        assert self._port_from_cmd(9) == "7009"

    def test_port_busy_message_port_10(self):
        """PortBusyError message must show 7010, not 70010."""

        def dead_spawn(cmd, *args, **kwargs):
            child = MagicMock()
            child.expect.side_effect = pexpect.EOF("refused")
            child.isalive.return_value = False
            child.close = MagicMock()
            return child

        device = DeviceRecord(
            name="test",
            type="edgeos",
            console_host="digi",
            console_port=10,
            description="",
        )
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(PortBusyError) as exc_info:
                run(device, "show version", spawn_fn=dead_spawn)
        assert "7010" in exc_info.value.message
        assert "70010" not in exc_info.value.message


# ---------------------------------------------------------------------------
# US-3 AC-5 and AC-6 — PortBusyError when SSH fails
# ---------------------------------------------------------------------------

class TestPortBusy:
    def test_port_busy_when_spawn_raises_eof(self):
        """If pexpect gets EOF immediately (port refused), raise PortBusyError."""

        def dead_spawn(cmd, *args, **kwargs):
            # Return a child that immediately reports EOF
            child = MagicMock()
            child.expect.side_effect = pexpect.EOF("Connection refused")
            child.isalive.return_value = False
            child.close = MagicMock()
            return child

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(PortBusyError) as exc_info:
                run(FAKE_DEVICE, "show version", spawn_fn=dead_spawn)
        assert "port busy" in exc_info.value.message.lower() or \
               "busy" in exc_info.value.message.lower()

    def test_no_retry_on_port_busy(self):
        """spawn_fn must be called exactly once — no retries."""
        call_count = 0

        def counting_dead_spawn(cmd, *args, **kwargs):
            nonlocal call_count
            call_count += 1
            child = MagicMock()
            child.expect.side_effect = pexpect.EOF("refused")
            child.isalive.return_value = False
            child.close = MagicMock()
            return child

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(PortBusyError):
                run(FAKE_DEVICE, "show version", spawn_fn=counting_dead_spawn)
        assert call_count == 1, f"Expected 1 spawn call, got {call_count}"


# ---------------------------------------------------------------------------
# US-4 AC-7 and AC-8 — SessionTimeoutError and cleanup
# ---------------------------------------------------------------------------

class TestSessionTimeout:
    def _make_timeout_spawn_at(self, fail_on_call: int):
        """Return a spawn_fn that times out on the Nth expect() call."""
        call_count = 0

        def timeout_spawn(cmd, *args, **kwargs):
            child = MagicMock()

            def counting_expect(*a, **kw):
                nonlocal call_count
                call_count += 1
                if call_count >= fail_on_call:
                    raise pexpect.TIMEOUT("Timed out")
                return 0

            child.expect.side_effect = counting_expect
            child.expect_list.side_effect = counting_expect
            child.sendline = MagicMock()
            child.send = MagicMock()
            child.isalive.return_value = True
            child.close = MagicMock()
            child.before = ""
            return child

        return timeout_spawn

    def test_timeout_waiting_for_digi_password(self):
        spawn_fn = self._make_timeout_spawn_at(fail_on_call=1)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises((SessionTimeoutError, PortBusyError)):
                run(FAKE_DEVICE, "show version", spawn_fn=spawn_fn)

    def test_timeout_waiting_for_device_login(self):
        spawn_fn = self._make_timeout_spawn_at(fail_on_call=2)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(SessionTimeoutError):
                run(FAKE_DEVICE, "show version", spawn_fn=spawn_fn)

    def test_timeout_waiting_for_op_prompt(self):
        spawn_fn = self._make_timeout_spawn_at(fail_on_call=4)
        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(SessionTimeoutError):
                run(FAKE_DEVICE, "show version", spawn_fn=spawn_fn)

    def test_timeout_cleanup_closes_child(self):
        """After a timeout, the pexpect child must be closed."""
        closed = []

        def timeout_spawn(cmd, *args, **kwargs):
            child = MagicMock()
            child.expect.side_effect = pexpect.TIMEOUT("Timed out")
            child.expect_list = MagicMock(side_effect=pexpect.TIMEOUT("Timed out"))
            child.sendline = MagicMock()
            child.send = MagicMock()
            child.isalive.return_value = True

            def mark_closed(*a, **kw):
                closed.append(True)

            child.close = mark_closed
            child.before = ""
            return child

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises((SessionTimeoutError, PortBusyError)):
                run(FAKE_DEVICE, "show version", spawn_fn=timeout_spawn)
        assert closed, "child.close() was never called after timeout"


# ---------------------------------------------------------------------------
# US-4 AC-6 — exception mid-session triggers cleanup
# ---------------------------------------------------------------------------

class TestExceptionCleanup:
    def test_cleanup_runs_on_mid_session_error(self):
        """An arbitrary error after login must still close the child."""
        closed = []
        call_count = 0

        def error_spawn(cmd, *args, **kwargs):
            child = MagicMock()

            def expect_side_effect(*a, **kw):
                nonlocal call_count
                call_count += 1
                if call_count <= 3:
                    return 0  # succeed for Digi pw, login, device pw
                raise RuntimeError("Unexpected error mid-session")

            child.expect.side_effect = expect_side_effect
            child.expect_list = MagicMock(side_effect=RuntimeError("Unexpected mid-session"))
            child.sendline = MagicMock()
            child.send = MagicMock()
            child.isalive.return_value = True
            child.before = ""

            def mark_closed(*a, **kw):
                closed.append(True)

            child.close = mark_closed
            return child

        with patch.dict(os.environ, DUMMY_ENV, clear=False):
            with pytest.raises(Exception):
                run(FAKE_DEVICE, "show version", spawn_fn=error_spawn)
        assert closed, "child.close() was never called after mid-session error"


# ---------------------------------------------------------------------------
# US-3 AC-7 — MissingCredentialError
# ---------------------------------------------------------------------------

class TestMissingCredentials:
    @pytest.mark.parametrize("missing_var", [
        "IGOR_DIGI_PASSWORD",
        "IGOR_DEVICE_USER",
        "IGOR_DEVICE_PASSWORD",
    ])
    def test_missing_env_var_raises(self, missing_var):
        # Set all three, then delete the one under test
        env = dict(DUMMY_ENV)
        with patch.dict(os.environ, env, clear=False):
            # Remove the specific variable
            saved = os.environ.pop(missing_var, None)
            try:
                with pytest.raises(MissingCredentialError) as exc_info:
                    run(FAKE_DEVICE, "show version", spawn_fn=spawn_fake_console, session_timeout=1)
                assert missing_var in exc_info.value.message
            finally:
                if saved is not None:
                    os.environ[missing_var] = saved

    def test_missing_digi_password_no_connection(self):
        """No spawn should occur when a credential is missing."""
        spawn_called = []

        def tracking_spawn(cmd, *args, **kwargs):
            spawn_called.append(True)
            return spawn_fake_console(cmd, *args, **kwargs)

        env = {k: v for k, v in DUMMY_ENV.items() if k != "IGOR_DIGI_PASSWORD"}
        with patch.dict(os.environ, env, clear=False):
            saved = os.environ.pop("IGOR_DIGI_PASSWORD", None)
            try:
                with pytest.raises(MissingCredentialError):
                    run(FAKE_DEVICE, "show version", spawn_fn=tracking_spawn, session_timeout=1)
            finally:
                if saved is not None:
                    os.environ["IGOR_DIGI_PASSWORD"] = saved
        assert not spawn_called, "spawn was called despite missing credentials"


# ---------------------------------------------------------------------------
# US-5 AC-1 and AC-2 — credentials not in output
# ---------------------------------------------------------------------------

class TestCredentialHygiene:
    def test_digi_password_not_in_output(self):
        output = _run_with_fake("show interfaces", IGOR_DIGI_PASSWORD="super-secret-digi")
        assert "super-secret-digi" not in output

    def test_device_password_not_in_output(self):
        output = _run_with_fake("show interfaces", IGOR_DEVICE_PASSWORD="super-secret-dev")
        assert "super-secret-dev" not in output

    def test_device_user_not_in_output(self):
        output = _run_with_fake("show interfaces", IGOR_DEVICE_USER="secret-user")
        assert "secret-user" not in output
