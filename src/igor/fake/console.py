"""Fake console server for tests and demos.

Emulates the prompt sequence that the serial transport expects:

  Digi password prompt  → accepts any input → device login: prompt
  login:                → accepts any user  → Password: prompt
  Password:             → accepts any pass  → op-mode prompt
  op-mode prompt        → accepts show cmd  → multi-page output + --More-- + final prompt
  op-mode prompt        → 'exit'            → login: (SSH closes)

The fake runs as a subprocess so pexpect.spawn() can drive it exactly the same
way it drives a real SSH session. The serial transport accepts an injectable
``spawn_fn`` parameter; tests pass ``spawn_fake_console()`` instead of the
real ``pexpect.spawn``.

Dummy credentials (no env vars needed in tests):
    DIGI_PASSWORD  : any string accepted
    DEVICE_USER    : any string accepted
    DEVICE_PASSWORD: any string accepted
"""
from __future__ import annotations

import os
import sys
import tty
import termios


# ---------------------------------------------------------------------------
# Prompt / output constants (shared with tests for easy comparison)
# ---------------------------------------------------------------------------

DIGI_PASSWORD_PROMPT = "password: "
DEVICE_LOGIN_PROMPT = "login: "
DEVICE_PASSWORD_PROMPT = "Password: "
OP_PROMPT = "$ "
PAGER_PROMPT = "--More--"

# Multi-page output emitted for any "show" command.  The fake sends page 1,
# then --More--, then page 2, then the op-mode prompt.
PAGE1 = (
    "GigabitEthernet0/0 is up\n"
    "  Hardware is GigabitEthernet\n"
    "  Internet address is 192.0.2.1/24\n"
)
PAGE2 = (
    "GigabitEthernet0/1 is down\n"
    "  Hardware is GigabitEthernet\n"
    "  Internet address is 192.0.2.2/24\n"
)
FULL_OUTPUT = PAGE1 + PAGE2


# ---------------------------------------------------------------------------
# Subprocess entry point
# ---------------------------------------------------------------------------

def _run_fake_console() -> None:
    """Main loop — runs inside the subprocess spawned by pexpect."""
    # Use raw, unbuffered stdout so pexpect gets bytes promptly.
    out = os.fdopen(sys.stdout.fileno(), "wb", buffering=0)
    fd = sys.stdin.fileno()
    inp = os.fdopen(fd, "rb", buffering=0)

    # Put stdin in cbreak mode so individual keystrokes are delivered
    # immediately without waiting for a newline.  Save the original
    # attributes so we can restore them on exit (best-effort).
    old_attrs = None
    try:
        old_attrs = termios.tcgetattr(fd)
        tty.setcbreak(fd)
    except termios.error:
        # stdin may not be a tty in some environments; carry on anyway.
        pass

    def send(text: str) -> None:
        out.write(text.encode())
        out.flush()

    def recv_line() -> str:
        """Read characters until \\n or \\r, return the stripped line."""
        buf = b""
        while True:
            ch = inp.read(1)
            if not ch or ch in (b"\n", b"\r"):
                return buf.decode(errors="replace").strip()
            buf += ch

    def recv_char() -> str:
        """Read and return exactly one character (for pager responses)."""
        ch = inp.read(1)
        return ch.decode(errors="replace") if ch else ""

    try:
        # State: Digi password prompt
        send(DIGI_PASSWORD_PROMPT)
        recv_line()  # accept any password

        # State: device login
        send("\r\n" + DEVICE_LOGIN_PROMPT)
        recv_line()  # accept any username

        # State: device password
        send(DEVICE_PASSWORD_PROMPT)
        recv_line()  # accept any password

        # State: op-mode prompt loop
        while True:
            send("\r\n" + OP_PROMPT)
            cmd = recv_line()
            cmd_lower = cmd.lower().strip()

            if cmd_lower == "exit":
                # Digi returns to login: when the device logs out
                send("\r\n" + DEVICE_LOGIN_PROMPT)
                return

            if cmd_lower.startswith("show"):
                # Emit page 1 then --More-- then page 2 then prompt.
                # The transport sends a single space with child.send(" ")
                # (no newline), so read exactly one character here.
                send("\r\n" + PAGE1 + PAGER_PROMPT)
                recv_char()  # consume the single keypress (e.g. space)
                send("\r\n" + PAGE2)
                # Loop back to top → will emit OP_PROMPT again
            else:
                send("\r\n% Unknown command.\r\n")
    finally:
        if old_attrs is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
            except termios.error:
                pass


# ---------------------------------------------------------------------------
# pexpect spawn helper for tests
# ---------------------------------------------------------------------------

def spawn_fake_console(
    _command: str,
    *args,
    **kwargs,
) -> "pexpect.spawn":  # type: ignore[name-defined]
    """Return a pexpect.spawn connected to the fake console subprocess.

    Drop-in replacement for ``pexpect.spawn(ssh_cmd, ...)``.
    The first positional argument (the SSH command string) is ignored.
    """
    import pexpect  # local import — not needed at module load in production
    from pathlib import Path

    # The subprocess needs src/ on PYTHONPATH so it can import igor.
    # conftest.py adds src/ to sys.path for the test process only; that
    # doesn't propagate to child processes spawned by pexpect.
    src_dir = str(Path(__file__).parents[2])  # .../igor/src
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}:{existing}" if existing else src_dir

    # Spawn *this* module as a subprocess.
    child = pexpect.spawn(
        sys.executable,
        ["-c", "from igor.fake.console import _run_fake_console; _run_fake_console()"],
        encoding="utf-8",
        timeout=10,
        env=env,
    )
    return child


if __name__ == "__main__":
    _run_fake_console()
