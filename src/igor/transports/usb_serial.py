"""USB serial console transport for Igor.

For a console cable plugged straight into the machine running Igor, such as a
USB serial adapter at /dev/ttyUSB0. There is no console server in the path,
so there is no Digi password step.

A router keeps its console session open after the last person walks away, so
Igor first finds out what state the console is in (US-9):
  login prompt      -> log in, run the command, log out
  op-mode prompt    -> run the command, log out
  config mode       -> do nothing, return ConfigModeError
  no answer         -> SessionTimeoutError naming the path and baud

Written by Claude Code from Kiro's spec in .kiro/specs/usb-serial. Kiro wrote
the requirements and design, then hit its monthly credit limit before the code.

Credential environment variables read at call time (never logged):
    IGOR_DEVICE_USER, IGOR_DEVICE_PASSWORD
"""
from __future__ import annotations

import re
from typing import Callable

import pexpect
import pexpect.fdpexpect

from igor.devices import DeviceRecord
from igor.errors import (
    ConfigModeError,
    LoginFailedError,
    PortBusyError,
    SessionTimeoutError,
)
from igor.transports.serial import _require_env, _strip_credentials

_SESSION_TIMEOUT = 30  # seconds per wait state

_LOGIN_RE = re.compile(r"login:\s*$", re.IGNORECASE | re.MULTILINE)
_PASSWORD_RE = re.compile(r"password:\s*$", re.IGNORECASE | re.MULTILINE)
_LOGIN_FAILED_RE = re.compile(
    r"Login incorrect|% Login invalid|% Authentication failed", re.IGNORECASE
)
# Config mode. EdgeOS prints "[edit]" on the line above a "#" prompt.
# IOS shows "(config...)#" in the prompt. Both patterns start at the start of
# a line, so when they tie with _OP_RE pexpect picks the earlier list entry.
_CONFIG_RE = re.compile(
    r"^\[edit[^\]\r\n]*\][ \t]*\r?\n[^\r\n]*#[ \t]*$"
    r"|^[^\r\n]*\(config[^)\r\n]*\)#[ \t]*$",
    re.MULTILINE,
)
# Op mode: a line ending in $ or # (EdgeOS, Linux) or > or # (IOS).
_OP_RE = re.compile(r"^[^\r\n]*[$#>][ \t]*$", re.MULTILINE)
_PAGER_RE = re.compile(r" ?--More-- ?|--- ?more ?---", re.IGNORECASE)


def run(
    device: DeviceRecord,
    command: str,
    *,
    open_fn: Callable | None = None,
    session_timeout: int = _SESSION_TIMEOUT,
) -> str:
    """Run one allowed *command* on *device* over its local serial console.

    The allowlist has already passed *command* (server.run_show does that
    before any transport is called).

    Raises:
        MissingCredentialError  a required env var is absent (port not opened)
        PortBusyError           the device path is missing or held by another program
        ConfigModeError         someone left the console in config mode
        LoginFailedError        the device rejected the login
        SessionTimeoutError     no expected prompt arrived in time
    """
    dev_user = _require_env("IGOR_DEVICE_USER")
    dev_pw = _require_env("IGOR_DEVICE_PASSWORD")

    if open_fn is None:
        open_fn = _open_serial
    child, close_port = open_fn(device, session_timeout)

    at_op_prompt = False
    output_parts: list[str] = []
    try:
        state = _discover_state(child, device, session_timeout)

        if state == "config":
            raise ConfigModeError(
                f"Device {device.name} console is in config mode. A human must "
                "finish or discard the edit before Igor can run commands."
            )

        if state == "login":
            _send_line(child, dev_user)
            try:
                child.expect(_PASSWORD_RE, timeout=session_timeout)
            except pexpect.TIMEOUT:
                raise SessionTimeoutError(
                    f"Timeout waiting for Password: prompt on {device.name}"
                )
            _send_line(child, dev_pw)
            try:
                idx = child.expect(
                    [_LOGIN_FAILED_RE, _CONFIG_RE, _OP_RE], timeout=session_timeout
                )
            except pexpect.TIMEOUT:
                raise SessionTimeoutError(
                    f"Timeout waiting for a prompt after login on {device.name}"
                )
            if idx == 0:
                # Never try again: repeated failures lock consoles and fill logs.
                raise LoginFailedError(
                    f"Login to {device.name} was rejected. Check IGOR_DEVICE_USER "
                    "and IGOR_DEVICE_PASSWORD. Igor did not retry."
                )
            if idx == 1:
                raise ConfigModeError(
                    f"Device {device.name} console is in config mode. A human must "
                    "finish or discard the edit before Igor can run commands."
                )

        at_op_prompt = True
        prompt_re = _confirm_prompt(child, device, session_timeout)

        _send_line(child, _with_no_more(device, command))
        while True:
            try:
                idx = child.expect([_PAGER_RE, prompt_re], timeout=session_timeout)
            except pexpect.TIMEOUT:
                raise SessionTimeoutError(
                    f"Timeout collecting output from {device.name}"
                )
            if child.before:
                output_parts.append(child.before)
            if idx == 0:
                child.send(" ")  # one key advances the pager, no Enter
            else:
                break

        _logout(child, prompt_re, session_timeout)
        at_op_prompt = False
    except Exception:
        _cleanup(child, at_op_prompt)
        close_port()
        raise
    close_port()

    raw = "".join(output_parts).replace("\r\n", "\n").replace("\r", "\n")
    return _strip_credentials(raw, dev_pw)


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def _discover_state(child, device: DeviceRecord, timeout: int) -> str:
    """Press Enter (at most twice) and classify the prompt that comes back."""
    for attempt in range(2):
        child.send("\r")
        try:
            idx = child.expect(
                [_LOGIN_RE, _CONFIG_RE, _OP_RE], timeout=timeout
            )
        except pexpect.TIMEOUT:
            if attempt == 0:
                continue
            raise SessionTimeoutError(
                f"No prompt from {device.name} on {device.serial_device} at "
                f"{device.baud} baud. Check the console cable and the baud setting."
            )
        return ("login", "config", "op")[idx]
    raise AssertionError("unreachable")


def _confirm_prompt(child, device: DeviceRecord, timeout: int) -> re.Pattern:
    """Press Enter once more and expect the identical prompt line back.

    A login banner can contain a line ending in "#" or ">", so the first match
    is only a candidate. Real prompts repeat exactly; banner lines do not.
    """
    candidate = (child.after or "").strip().splitlines()[-1].strip()
    exact = re.compile(r"^[ \t]*" + re.escape(candidate) + r"[ \t]*$", re.MULTILINE)
    child.send("\r")
    try:
        idx = child.expect([exact, _CONFIG_RE, _OP_RE], timeout=timeout)
    except pexpect.TIMEOUT:
        raise SessionTimeoutError(
            f"Timeout confirming the prompt on {device.name}"
        )
    if idx == 1:
        raise ConfigModeError(
            f"Device {device.name} console is in config mode. A human must "
            "finish or discard the edit before Igor can run commands."
        )
    if idx == 2:
        # The first match was a banner line; this one is the real prompt.
        candidate = (child.after or "").strip().splitlines()[-1].strip()
        exact = re.compile(
            r"^[ \t]*" + re.escape(candidate) + r"[ \t]*$", re.MULTILINE
        )
    return exact


def _with_no_more(device: DeviceRecord, command: str) -> str:
    """EdgeOS pages show output through less; ask for it unpaged instead."""
    if device.type == "edgeos" and "|" not in command:
        return f"{command} | no-more"
    return command


def _logout(child, prompt_re: re.Pattern, timeout: int) -> None:
    """Send exit from the op-mode prompt only (never at login or password)."""
    _send_line(child, "exit")
    try:
        idx = child.expect([_LOGIN_RE, prompt_re], timeout=timeout)
    except (pexpect.TIMEOUT, pexpect.EOF):
        return
    if idx == 1:
        # Some consoles need a second exit (for example after "enable" on IOS).
        _send_line(child, "exit")
        try:
            child.expect(_LOGIN_RE, timeout=timeout)
        except (pexpect.TIMEOUT, pexpect.EOF):
            pass


def _cleanup(child, at_op_prompt: bool) -> None:
    """On error, log out only if we know we're at the op-mode prompt."""
    if at_op_prompt:
        try:
            _send_line(child, "exit")
            child.expect([_LOGIN_RE], timeout=3)
        except Exception:
            pass


def _send_line(child, text: str) -> None:
    # A console expects the Enter key (CR), not a Unix newline.
    child.send(text + "\r")


def _open_serial(device: DeviceRecord, timeout: int):
    """Open the serial device exclusively and wrap it for pexpect."""
    import serial  # pyserial

    try:
        port = serial.Serial(
            device.serial_device,
            baudrate=device.baud,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
            timeout=0,
            exclusive=True,
        )
    except (serial.SerialException, OSError) as exc:
        raise PortBusyError(
            f"port busy or missing: {device.serial_device} ({exc}). Igor did not retry."
        ) from exc
    child = pexpect.fdpexpect.fdspawn(
        port.fileno(), encoding="utf-8", codec_errors="replace", timeout=timeout
    )
    return child, port.close
