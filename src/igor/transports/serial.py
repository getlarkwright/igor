"""Serial console transport for Igor.

Opens a pexpect session to the Digi CM 32, drives the prompt state machine,
runs one read-only command, and logs out. Returns raw output.

The ``spawn_fn`` parameter is injectable so tests can substitute the fake
console instead of a real SSH connection.

Credential environment variables read at call time (never logged):
    IGOR_DIGI_PASSWORD  — Digi CM 32 login password
    IGOR_DEVICE_USER    — Device console username
    IGOR_DEVICE_PASSWORD — Device console password

SSH options for the Digi (SHA-1 era crypto, US-3 AC-1):
    -oKexAlgorithms=+diffie-hellman-group1-sha1
    -oHostKeyAlgorithms=+ssh-rsa
    -oPubkeyAcceptedAlgorithms=+ssh-rsa
    -oStrictHostKeyChecking=accept-new
"""
from __future__ import annotations

import os
import re
from typing import Callable

import pexpect

from igor.devices import DeviceRecord
from igor.errors import (
    MissingCredentialError,
    PortBusyError,
    SessionTimeoutError,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SSH_OPTIONS = [
    "-oKexAlgorithms=+diffie-hellman-group1-sha1",
    "-oHostKeyAlgorithms=+ssh-rsa",
    "-oPubkeyAcceptedAlgorithms=+ssh-rsa",
    "-oStrictHostKeyChecking=accept-new",
]

# Prompt patterns
_DIGI_PASSWORD_RE = re.compile(r"password:", re.IGNORECASE)
_DEVICE_LOGIN_RE = re.compile(r"login:", re.IGNORECASE)
_DEVICE_PASSWORD_RE = re.compile(r"Password:")
# EdgeOS op-mode prompt ends with "$ " or "# ".  Match a line ending with
# one of these (possibly preceded by hostname/vrf info).
_OP_PROMPT_RE = re.compile(r"[$#]\s*$", re.MULTILINE)
_PAGER_RE = re.compile(r"--More--|--- ?more ?---", re.IGNORECASE)
_SESSION_TIMEOUT = 30  # seconds per wait state


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def run(
    device: DeviceRecord,
    command: str,
    *,
    spawn_fn: Callable | None = None,
    session_timeout: int = _SESSION_TIMEOUT,
) -> str:
    """Run *command* on *device* via the Digi console server.

    Returns the raw device output (minus credential lines).

    Args:
        session_timeout: Seconds to wait at each prompt state (default 30).
                         Pass a small value (e.g. 1) in tests that exercise
                         timeout paths so the suite doesn't wait 30 s each time.

    Raises:
        MissingCredentialError  — a required env var is absent (no connection opened).
        PortBusyError           — SSH connect failed / EOF before Digi password prompt.
        SessionTimeoutError     — pexpect timeout in any state.
    """
    # --- Credential check (US-3 AC-7): fail before opening any connection ---
    digi_pw = _require_env("IGOR_DIGI_PASSWORD")
    dev_user = _require_env("IGOR_DEVICE_USER")
    dev_pw = _require_env("IGOR_DEVICE_PASSWORD")

    if spawn_fn is None:
        spawn_fn = pexpect.spawn

    ssh_cmd = _build_ssh_cmd(device)
    child = spawn_fn(ssh_cmd, encoding="utf-8", timeout=session_timeout)

    output_parts: list[str] = []
    at_op_prompt = False  # exit is only ever sent from the op-mode prompt
    try:
        # ----- State: WAIT_DIGI_PASSWORD -----
        try:
            child.expect(_DIGI_PASSWORD_RE, timeout=session_timeout)
        except pexpect.EOF:
            raise PortBusyError(
                f"port busy: could not connect to {device.console_host} "
                f"port {7000 + device.console_port}"
            )
        except pexpect.TIMEOUT:
            raise SessionTimeoutError(
                f"Timeout waiting for Digi password prompt on "
                f"{device.console_host}:{7000 + device.console_port}"
            )

        child.sendline(digi_pw)

        # ----- State: WAIT_DEVICE_LOGIN -----
        try:
            child.expect(_DEVICE_LOGIN_RE, timeout=session_timeout)
        except pexpect.TIMEOUT:
            raise SessionTimeoutError(
                f"Timeout waiting for device login: prompt "
                f"(device: {device.name})"
            )

        child.sendline(dev_user)

        # ----- State: WAIT_DEVICE_PASSWORD -----
        try:
            child.expect(_DEVICE_PASSWORD_RE, timeout=session_timeout)
        except pexpect.TIMEOUT:
            raise SessionTimeoutError(
                f"Timeout waiting for device Password: prompt "
                f"(device: {device.name})"
            )

        child.sendline(dev_pw)

        # ----- State: WAIT_OP_PROMPT -----
        try:
            child.expect(_OP_PROMPT_RE, timeout=session_timeout)
        except pexpect.TIMEOUT:
            raise SessionTimeoutError(
                f"Timeout waiting for op-mode prompt "
                f"(device: {device.name})"
            )

        at_op_prompt = True

        # Build an exact-match pattern from the prompt pexpect just matched.
        # child.after is the text that matched _OP_PROMPT_RE (e.g. "ubnt@er4:~$").
        # We escape it and anchor it so a line of output that merely ends in
        # "$" or "#" (e.g. a shell variable reference) is not mistaken for
        # the prompt.
        _raw_prompt = (child.after or "").strip()
        if _raw_prompt:
            _prompt_re = re.compile(
                r"^" + re.escape(_raw_prompt) + r"\s*$", re.MULTILINE
            )
        else:
            _prompt_re = _OP_PROMPT_RE  # fallback: should not happen on real gear

        child.sendline(command)

        # ----- State: COLLECT_OUTPUT -----
        while True:
            patterns = [_PAGER_RE, _prompt_re]
            try:
                idx = child.expect(patterns, timeout=session_timeout)
            except pexpect.TIMEOUT:
                raise SessionTimeoutError(
                    f"Timeout collecting output from {device.name}"
                )

            # Accumulate whatever arrived before the matched pattern
            if child.before:
                output_parts.append(child.before)

            if idx == 0:
                # Pager — send space to continue (US-4 AC-2)
                child.send(" ")
            else:
                # Op-mode prompt back — command output complete
                break

        # ----- State: LOGOUT (US-4 AC-3 and AC-4) -----
        at_op_prompt = False
        child.sendline("exit")
        try:
            idx = child.expect(
                [_DEVICE_LOGIN_RE, _prompt_re], timeout=session_timeout
            )
        except pexpect.TIMEOUT:
            # Best-effort: proceed to close
            idx = -1

        if idx == 1:
            # Still at op-mode prompt — send exit again
            child.sendline("exit")
            try:
                child.expect(_DEVICE_LOGIN_RE, timeout=session_timeout)
            except (pexpect.TIMEOUT, pexpect.EOF):
                pass

    except Exception:
        _cleanup(child, at_op_prompt)
        raise
    else:
        # Normal path — close cleanly (US-4 AC-5)
        child.close()

    raw = "".join(output_parts)
    return _strip_credentials(raw, digi_pw, dev_pw)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _require_env(name: str) -> str:
    """Return the value of env var *name* or raise MissingCredentialError."""
    value = os.environ.get(name)
    if not value:
        raise MissingCredentialError(
            f"Missing required environment variable: {name}"
        )
    return value


def _build_ssh_cmd(device: DeviceRecord) -> str:
    port = 7000 + device.console_port
    opts = " ".join(_SSH_OPTIONS)
    return f"ssh {opts} -p {port} {device.console_host}"


def _cleanup(child: pexpect.spawn, at_op_prompt: bool = False) -> None:  # type: ignore[name-defined]
    """Best-effort cleanup: always close the pexpect child (US-4 AC-6 to AC-8).

    Send exit only when the session is known to be at the op-mode prompt.
    At a login: or password prompt, "exit" would be read as a username and
    start a run of failed logins (spec review fix, requirements US-4 AC-6).
    """
    try:
        if at_op_prompt and child.isalive():
            child.sendline("exit")
            try:
                child.expect([r"login:", r"[$#]\s*$"], timeout=3)
            except Exception:
                pass
    except Exception:
        pass
    try:
        child.close(force=True)
    except Exception:
        pass


def _strip_credentials(output: str, *secrets: str) -> str:
    """Remove any lines that contain a secret value (US-5 AC-1 and AC-2)."""
    lines = output.splitlines(keepends=True)
    result = []
    for line in lines:
        if any(s and s in line for s in secrets):
            continue
        result.append(line)
    return "".join(result)
