"""Serial transport never sends "exit" at a login or password prompt.

Spec review fix from 12-01 (requirements US-4 AC-6): at a login: prompt,
"exit" would be taken as a username and start a run of failed logins.
Written by Claude Code.
"""
from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pexpect
import pytest

from igor.devices import DeviceRecord
from igor.errors import SessionTimeoutError
from igor.transports import serial

DEV = DeviceRecord(name="er4", type="edgeos", transport="serial",
                   console_host="digi.example.lan", console_port=9)
ENV = {"IGOR_DIGI_PASSWORD": "d", "IGOR_DEVICE_USER": "u", "IGOR_DEVICE_PASSWORD": "p"}


def _child_failing_at(call_no: int):
    child = MagicMock()
    child.isalive.return_value = True
    child.before, child.after = "", "u@er4:~$"
    calls = {"n": 0}

    def expect(*a, **k):
        calls["n"] += 1
        if calls["n"] == call_no:
            raise pexpect.TIMEOUT("timeout")
        return 0

    child.expect.side_effect = expect
    return child


@pytest.mark.parametrize("fail_at, where", [(2, "login:"), (3, "Password:"), (4, "op prompt")])
def test_no_exit_before_op_prompt(fail_at, where):
    child = _child_failing_at(fail_at)
    with patch.dict(os.environ, ENV, clear=False):
        with pytest.raises(SessionTimeoutError):
            serial.run(DEV, "show version", spawn_fn=lambda *a, **k: child, session_timeout=1)
    sent = [c.args[0] for c in child.sendline.call_args_list]
    assert "exit" not in sent, f"exit sent while waiting for {where}: {sent}"
    child.close.assert_called()


def test_exit_sent_when_error_happens_after_op_prompt():
    child = _child_failing_at(5)        # timeout while collecting output
    with patch.dict(os.environ, ENV, clear=False):
        with pytest.raises(SessionTimeoutError):
            serial.run(DEV, "show version", spawn_fn=lambda *a, **k: child, session_timeout=1)
    sent = [c.args[0] for c in child.sendline.call_args_list]
    assert "exit" in sent
