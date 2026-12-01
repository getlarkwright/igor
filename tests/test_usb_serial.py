"""Tests for the USB serial console transport (US-8 to US-14).

A pty pair stands in for the serial line: the transport drives the master
side through pexpect, and a scripted console runs on the slave side in a
thread. No hardware and no real credentials.

Written by Claude Code (Kiro hit its monthly credit limit before this step).
"""
from __future__ import annotations

import os
import select
import threading
import tty
from unittest.mock import patch

import pexpect.fdpexpect
import pytest

from igor.devices import DeviceRecord
from igor.errors import (
    ConfigModeError,
    LoginFailedError,
    MissingCredentialError,
    PortBusyError,
    SessionTimeoutError,
)
from igor.transports import usb_serial

USER, PW = "admin-dummy", "pass-dummy"
ENV = {"IGOR_DEVICE_USER": USER, "IGOR_DEVICE_PASSWORD": PW}

ER12 = DeviceRecord(name="er12", type="edgeos", transport="usb-serial",
                    serial_device="/dev/fake-ttyUSB0", baud=115200)
IOSSW = DeviceRecord(name="oldsw", type="ios", transport="usb-serial",
                     serial_device="/dev/fake-ttyUSB1", baud=9600)

PAGE1 = "Interface    IP Address        S/L  Description\r\neth0         -                 A/D\r\n"
PAGE2 = "eth1         -                 A/D\r\neth11        -                 A/D\r\n"


class FakeConsole(threading.Thread):
    """Scripted router console on one end of a pty."""

    def __init__(self, fd, start="login", prompt="admin@er12:~$ ", banner="",
                 pages=1, silent=False):
        super().__init__(daemon=True)
        self.fd, self.state, self.prompt = fd, start, prompt
        self.banner, self.pages, self.silent = banner, pages, silent
        self.lines: list[str] = []      # every line received, in order
        self.cr_count = 0
        self.login_attempts = 0
        self._await = "user"
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def w(self, text: str):
        os.write(self.fd, text.encode())

    def _read_char(self, timeout=0.05) -> str | None:
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return None
        try:
            b = os.read(self.fd, 1)
        except OSError:
            return None
        return b.decode(errors="replace") if b else None

    def run(self):
        buf = ""
        while not self._stop.is_set():
            ch = self._read_char()
            if ch is None:
                continue
            if ch in ("\r", "\n"):
                if ch == "\r":
                    self.cr_count += 1
                self.lines.append(buf)
                if not self.silent:
                    self._on_line(buf)
                buf = ""
            else:
                buf += ch

    def _on_line(self, line: str):
        if self.state == "config":
            self.w("\r\n[edit]\r\nadmin@er12# " if "er12" in self.prompt
                   else "\r\nOLDSW(config)#")
        elif self.state == "login":
            if self._await == "user":
                if line == "":
                    self.w("\r\n\r\ner12 login: ")
                else:
                    self.login_attempts += 1
                    self._user = line
                    self._await = "pw"
                    self.w("\r\nPassword: ")
            else:
                self._await = "user"
                if self._user == USER and line == PW:
                    self.state = "op"
                    self.w("\r\nWelcome to EdgeOS\r\n" + self.banner + self.prompt)
                else:
                    self.w("\r\n\r\nLogin incorrect\r\ner12 login: ")
        elif self.state == "op":
            if line == "":
                self.w("\r\n" + self.prompt)
            elif line == "exit":
                self.state = "login"
                self.w("\r\nlogout\r\n\r\ner12 login: ")
            elif line.startswith("show"):
                self.w("\r\n" + PAGE1)
                if self.pages > 1:
                    self.w(" --More-- ")
                    while not self._stop.is_set():
                        c = self._read_char(0.2)
                        if c == " ":
                            break
                    self.w("\r" + " " * 10 + "\r" + PAGE2)
                self.w(self.prompt)
            else:
                self.w("\r\n" + self.prompt)


@pytest.fixture
def line():
    """A pty pair: (master fd for Igor, slave fd for the fake console)."""
    master, slave = os.openpty()
    tty.setraw(slave)
    consoles: list[FakeConsole] = []
    yield master, slave, consoles
    for c in consoles:
        c.stop()
    for fd in (master, slave):
        try:
            os.close(fd)
        except OSError:
            pass


def _run(line, device, command="show interfaces", timeout=2, **console_kw):
    master, slave, consoles = line
    console = FakeConsole(slave, **console_kw)
    consoles.append(console)
    console.start()

    def open_fn(dev, t):
        return pexpect.fdpexpect.fdspawn(master, encoding="utf-8", timeout=t), (lambda: None)

    with patch.dict(os.environ, ENV, clear=False):
        try:
            out = usb_serial.run(device, command, open_fn=open_fn, session_timeout=timeout)
        finally:
            console.stop()
    return out, console


# --- US-9: console state discovery --------------------------------------------

def test_login_then_run_then_logout(line):
    out, con = _run(line, ER12)
    assert "eth0" in out
    assert con.login_attempts == 1
    assert "show interfaces | no-more" in con.lines   # EdgeOS output unpaged
    assert con.lines[-1] == "exit"
    assert con.state == "login"                        # left logged out


def test_already_logged_in_skips_login(line):
    out, con = _run(line, ER12, start="op")
    assert "eth0" in out
    assert con.login_attempts == 0
    assert con.lines[-1] == "exit"


def test_config_mode_edgeos_refuses_and_sends_nothing(line):
    with pytest.raises(ConfigModeError) as exc:
        _run(line, ER12, start="config")
    assert "config mode" in exc.value.message
    _, slave, consoles = line
    sent = [l for l in consoles[0].lines if l]
    assert sent == []                                  # no command, no exit, no "exit discard"


def test_config_mode_ios_refuses(line):
    with pytest.raises(ConfigModeError):
        _run(line, IOSSW, start="config", prompt="OLDSW#")


def test_silent_console_times_out_after_two_enters(line):
    with pytest.raises(SessionTimeoutError) as exc:
        _run(line, ER12, timeout=1, silent=True)
    msg = exc.value.message
    assert "/dev/fake-ttyUSB0" in msg and "115200" in msg and "cable" in msg
    assert line[2][0].cr_count == 2


# --- US-10: login -------------------------------------------------------------

def test_login_rejected_is_not_retried(line):
    with patch.dict(os.environ, {"IGOR_DEVICE_PASSWORD": "wrong"}, clear=False):
        master, slave, consoles = line
        con = FakeConsole(slave)
        consoles.append(con)
        con.start()
        def open_fn(dev, t):
            return pexpect.fdpexpect.fdspawn(master, encoding="utf-8", timeout=t), (lambda: None)
        with patch.dict(os.environ, {"IGOR_DEVICE_USER": USER}, clear=False):
            with pytest.raises(LoginFailedError):
                usb_serial.run(ER12, "show version", open_fn=open_fn, session_timeout=2)
        con.stop()
    assert con.login_attempts == 1
    assert "exit" not in con.lines                     # never "exit" at a login prompt


def test_banner_line_ending_in_hash_is_not_taken_as_prompt(line):
    out, con = _run(line, ER12, banner="##############\r\n")
    assert "eth0" in out


# --- US-11: output and pager --------------------------------------------------

def test_pager_is_answered_with_one_space(line):
    out, con = _run(line, IOSSW, command="show interfaces", prompt="OLDSW>", pages=2)
    assert "eth0" in out and "eth11" in out
    assert "--More--" not in out
    assert "show interfaces" in con.lines              # IOS command sent as-is


# --- US-12: credential hygiene ------------------------------------------------

def test_password_never_in_output(line):
    out, _ = _run(line, ER12)
    assert PW not in out


# --- US-8: port lifecycle -----------------------------------------------------

def test_missing_credentials_never_open_the_port():
    called = []
    with patch.dict(os.environ, {}, clear=True):
        with pytest.raises(MissingCredentialError):
            usb_serial.run(ER12, "show version", open_fn=lambda *a: called.append(1))
    assert called == []


def test_missing_device_path_is_port_busy_or_missing():
    dev = DeviceRecord(name="gone", type="edgeos", transport="usb-serial",
                       serial_device="/dev/igor-no-such-tty", baud=115200)
    with patch.dict(os.environ, ENV, clear=False):
        with pytest.raises(PortBusyError) as exc:
            usb_serial.run(dev, "show version", session_timeout=1)
    assert "/dev/igor-no-such-tty" in exc.value.message


def test_device_held_by_another_program_is_port_busy():
    serial = pytest.importorskip("serial")
    master, slave = os.openpty()
    path = os.ttyname(slave)
    holder = serial.Serial(path, exclusive=True)
    try:
        dev = DeviceRecord(name="held", type="edgeos", transport="usb-serial",
                           serial_device=path, baud=115200)
        with patch.dict(os.environ, ENV, clear=False):
            with pytest.raises(PortBusyError) as exc:
                usb_serial.run(dev, "show version", session_timeout=1)
        assert path in exc.value.message
    finally:
        holder.close()
        os.close(master)
        os.close(slave)
