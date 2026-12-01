"""Telnet transport for Igor.

Logs in to a device over Telnet, runs one read-only show command, and logs out.
Returns raw output as a string.

Public API::

    run(device, command, *, open_connection_fn=None, session_timeout=15) -> str

Credentials are read from environment variables at call time (never logged):
    IGOR_TELNET_USER      — Telnet login username
    IGOR_TELNET_PASSWORD  — Telnet login password

Design notes
------------
* Synchronous wrapper around asyncio.run() so callers (server.py, tests) do
  not need to manage an event loop.
* open_connection_fn is injectable for tests: it must have the same signature
  as asyncio.open_connection, returning (reader, writer).  Pass None to use
  the real connection.
* IAC sequences arriving from the server are silently consumed during reads so
  that devices that send Telnet option negotiations do not confuse the state
  machine.  The fake switch sends none, but real 2950s do.
* US-3 AC-1: allowlist.check() is called by the caller (server.py) before run()
  is called.  run() itself does not call it — separation of concerns.
* US-3 AC-12: credential values are stripped from the returned output.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import os
import re
from typing import Callable

from igor.devices import DeviceRecord
from igor.errors import MissingCredentialError, PortBusyError, SessionTimeoutError

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_USERNAME_PROMPT_RE = re.compile(r"[Uu]sername\s*:", re.IGNORECASE)
_PASSWORD_PROMPT_RE = re.compile(r"[Pp]assword\s*:", re.IGNORECASE)
_OP_PROMPT_RE = re.compile(r">\s*$", re.MULTILINE)
_MORE_MARKER = " --More-- "


# ---------------------------------------------------------------------------
# IAC stripping
# ---------------------------------------------------------------------------

_IAC = 0xFF
_WILL = 0xFB
_WONT = 0xFC
_DO = 0xFD
_DONT = 0xFE


def _strip_iac(buf: str) -> str:
    """Remove any raw IAC sequences that leaked through as latin-1 characters."""
    # telnetlib3/asyncio with encoding='latin-1' may pass IAC bytes as chars.
    # We work with decoded strings, so look for chr(255) sequences.
    result = []
    i = 0
    data = [ord(c) for c in buf]
    while i < len(data):
        if data[i] == _IAC:
            if i + 1 < len(data):
                cmd = data[i + 1]
                if cmd in (_WILL, _WONT, _DO, _DONT):
                    i += 3
                elif cmd == _IAC:
                    result.append(chr(0xFF))
                    i += 2
                else:
                    i += 2
            else:
                i += 1
        else:
            result.append(chr(data[i]))
            i += 1
    return "".join(result)


# ---------------------------------------------------------------------------
# Async core
# ---------------------------------------------------------------------------

async def _run_async(
    device: DeviceRecord,
    command: str,
    username: str,
    password: str,
    open_connection_fn: Callable | None,
    session_timeout: float,
) -> str:
    """Asyncio implementation of the Telnet state machine."""
    if open_connection_fn is None:
        open_connection_fn = asyncio.open_connection

    # --- CONNECT ---
    try:
        reader, writer = await asyncio.wait_for(
            open_connection_fn(device.telnet_host, device.telnet_port),
            timeout=session_timeout,
        )
    except (ConnectionRefusedError, OSError) as exc:
        raise PortBusyError(
            f"port busy: could not connect to {device.telnet_host}:{device.telnet_port}: {exc}"
        ) from exc
    except asyncio.TimeoutError:
        raise PortBusyError(
            f"port busy: connection to {device.telnet_host}:{device.telnet_port} timed out"
        )

    output_parts: list[str] = []

    async def recv_until(pattern: re.Pattern, timeout: float) -> str:
        """Accumulate text until *pattern* matches, return all accumulated text."""
        buf = ""
        try:
            async with asyncio.timeout(timeout):
                while True:
                    chunk = await reader.read(256)
                    if not chunk:
                        # EOF
                        return buf
                    if isinstance(chunk, bytes):
                        text = chunk.decode("latin-1", errors="replace")
                    else:
                        text = chunk
                    text = _strip_iac(text)
                    buf += text
                    if pattern.search(buf):
                        return buf
        except asyncio.TimeoutError:
            raise SessionTimeoutError(
                f"Timeout on {device.name} waiting for {pattern.pattern!r}"
            )

    def _extract_prompt(buf: str) -> re.Pattern:
        """Return a pattern that matches exactly the last non-empty line of *buf*.

        After the login handshake the device has printed something like
        "OLDSW-2950>" or "OLDSW-2950#".  We capture that exact string and
        require it to appear anchored at the start of a line so that a line of
        output that merely *ends* with ">" (e.g. "enable password <removed>")
        does not look like a prompt.
        """
        lines = [l.strip() for l in buf.splitlines() if l.strip()]
        prompt_text = lines[-1] if lines else ">"
        return re.compile(r"^" + re.escape(prompt_text) + r"\s*$", re.MULTILINE)

    async def send(text: str) -> None:
        if isinstance(writer, asyncio.StreamWriter):
            writer.write(text.encode())
            await writer.drain()
        else:
            # telnetlib3 writer — write() accepts str
            writer.write(text)
            await writer.drain()

    try:
        # --- WAIT_USERNAME_PROMPT ---
        await recv_until(_USERNAME_PROMPT_RE, session_timeout)

        # --- SEND USERNAME ---
        await send(username + "\r\n")

        # --- WAIT_PASSWORD_PROMPT ---
        await recv_until(_PASSWORD_PROMPT_RE, session_timeout)

        # --- SEND PASSWORD ---
        await send(password + "\r\n")

        # --- WAIT_OP_PROMPT ---
        login_buf = await recv_until(_OP_PROMPT_RE, session_timeout)

        # Build an exact-match pattern from the prompt the device just sent.
        # This prevents a line of output that merely ends in ">" (e.g.
        # "enable password <removed>") from being mistaken for the prompt.
        prompt_re = _extract_prompt(login_buf)

        # --- SEND COMMAND ---
        await send(command + "\r\n")

        # --- COLLECT_OUTPUT ---
        buf = ""
        try:
            async with asyncio.timeout(session_timeout):
                while True:
                    chunk = await reader.read(256)
                    if not chunk:
                        break
                    if isinstance(chunk, bytes):
                        text = chunk.decode("latin-1", errors="replace")
                    else:
                        text = chunk
                    text = _strip_iac(text)
                    buf += text

                    if _MORE_MARKER in buf:
                        # Strip the --More-- marker and send space to continue
                        buf = buf.replace(_MORE_MARKER, "")
                        await send(" ")
                        continue

                    if prompt_re.search(buf):
                        # Strip the trailing op-mode prompt from output
                        buf = prompt_re.sub("", buf)
                        break
        except asyncio.TimeoutError:
            raise SessionTimeoutError(
                f"Timeout collecting output from {device.name}"
            )

        output_parts.append(buf)

        # --- LOGOUT ---
        await send("exit\r\n")
        try:
            async with asyncio.timeout(min(session_timeout, 5.0)):
                # Drain remaining data until EOF or new prompt
                while True:
                    chunk = await reader.read(256)
                    if not chunk:
                        break
        except (asyncio.TimeoutError, Exception):
            pass

    except (PortBusyError, SessionTimeoutError, MissingCredentialError):
        _close_writer(writer)
        raise
    except Exception as exc:
        _close_writer(writer)
        raise
    else:
        _close_writer(writer)

    raw = "".join(output_parts)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    return _strip_credentials(raw, username, password)


def _close_writer(writer) -> None:
    """Best-effort writer close (US-3 AC-8, AC-11)."""
    try:
        writer.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Public synchronous API
# ---------------------------------------------------------------------------

def run(
    device: DeviceRecord,
    command: str,
    *,
    open_connection_fn: Callable | None = None,
    session_timeout: float = 15.0,
) -> str:
    """Run *command* on *device* via Telnet and return the raw output.

    Args:
        open_connection_fn: Callable with the same signature as
            asyncio.open_connection; substitute in tests to use the
            fake switch without hitting real network.
        session_timeout: Seconds to wait at each prompt state (default 15).

    Raises:
        MissingCredentialError  — IGOR_TELNET_USER or IGOR_TELNET_PASSWORD absent.
        PortBusyError           — connection refused or timeout.
        SessionTimeoutError     — prompt wait timed out.
    """
    # US-3 AC-4: credential check before any connection
    username = _require_env("IGOR_TELNET_USER")
    password = _require_env("IGOR_TELNET_PASSWORD")

    coro = _run_async(
        device,
        command,
        username,
        password,
        open_connection_fn,
        session_timeout,
    )

    # asyncio.run() cannot be called from inside a running event loop (e.g.
    # FastMCP's loop).  When we detect one, run the coroutine in a worker
    # thread that gets its own fresh event loop instead.
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        def _run_in_thread() -> str:
            return asyncio.run(coro)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_run_in_thread)
            return future.result(timeout=session_timeout + 10)
    else:
        return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise MissingCredentialError(
            f"Missing required environment variable: {name}"
        )
    return value


def _strip_credentials(output: str, *secrets: str) -> str:
    """Remove any lines that contain a secret value (US-3 AC-12)."""
    lines = output.splitlines(keepends=True)
    result = []
    for line in lines:
        if any(s and s in line for s in secrets):
            continue
        result.append(line)
    return "".join(result)
