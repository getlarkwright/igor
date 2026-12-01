# Design: usb-serial slice

---

## Modules changed or added

| Module | Change |
|---|---|
| `src/igor/transports/usb_serial.py` | **New.** Opens the serial port with pyserial, drives the console state machine with `pexpect.fdpexpect.fdspawn`, returns raw output. |
| `src/igor/devices.py` | Add `serial_device: str = ""` and `baud: int = 115200` to `DeviceRecord`. Read both fields in `load()`. |
| `src/igor/errors.py` | Add `ConfigModeError` for the case where the console is left in config mode. |
| `src/igor/server.py` | Add `"usb-serial"` branch in `run_show` dispatch. |
| `pyproject.toml` | Add `pyserial` to `[project.dependencies]`. |
| `devices.yaml` | Add commented-out `er12` example entry. |
| `tests/test_usb_serial.py` | **New.** Full test suite using `os.openpty()` fake serial line. |

---

## Data flow: run_show → usb_serial.run

```
run_show(device_name, command)
  │  device.transport == "usb-serial"
  ▼
usb_serial.run(device, command)
  │  1. _require_env(IGOR_DEVICE_USER, IGOR_DEVICE_PASSWORD)
  │  2. serial.Serial(device.serial_device, device.baud, ...)  → fd
  │  3. pexpect.fdpexpect.fdspawn(fd)                          → child
  │  4. state machine (see below)
  │  5. return _strip_credentials(raw_output, dev_pw)
  ▼
run_show  →  { output, summary, error }
```

---

## pyserial + fdspawn integration

pyserial opens the port as a file-like object. `serial.Serial.fd` exposes the
underlying file descriptor. `pexpect.fdpexpect.fdspawn(fd)` wraps it so the same
`expect` / `sendline` / `send` API used in `serial.py` can drive the port without
modification. This is the only place pyserial is used; everything else is pexpect.

```python
import serial as pyserial
from pexpect import fdpexpect

port = pyserial.Serial(
    device.serial_device,
    baudrate=device.baud,
    bytesize=pyserial.EIGHTBITS,
    parity=pyserial.PARITY_NONE,
    stopbits=pyserial.STOPBITS_ONE,
    xonxoff=False,
    rtscts=False,
    timeout=0,          # non-blocking reads; pexpect sets its own timeout
)
child = fdpexpect.fdspawn(port.fd, encoding="utf-8", timeout=session_timeout)
```

The port is closed in a `finally` block: `port.close()` and `child.close()`.

---

## Console state machine

Differences from the Digi serial machine:
- No Digi password step.
- After opening, send `\r` and discover the current console state.
- Three possible states: login prompt, op-mode prompt, config-mode prompt.
- One retry of the carriage return before giving up.

```
START
  │
  │  open serial port (pyserial)
  │  fdspawn(port.fd)
  ▼
DISCOVER_STATE
  │  send: \r
  │  expect_list (timeout=session_timeout):
  │    0 → login:              → WAIT_DEVICE_LOGIN
  │    1 → op-mode prompt      → WAIT_OP_PROMPT  (already logged in)
  │    2 → config-mode prompt  → raise ConfigModeError (no exit sent)
  │    TIMEOUT                 → retry once (send \r again, same expect)
  │                            → if still TIMEOUT → SessionTimeoutError
  ▼
  ┌─────────────────────────────────────────────────────────────────────┐
  │  PATH A — login prompt present                                      │
  │                                                                     │
  │  WAIT_DEVICE_LOGIN                                                  │
  │    send: IGOR_DEVICE_USER                                           │
  │    expect: Password:   (TIMEOUT → SessionTimeoutError)              │
  │                                                                     │
  │  WAIT_DEVICE_PASSWORD                                               │
  │    send: IGOR_DEVICE_PASSWORD                                       │
  │    expect: op-mode prompt  (TIMEOUT → SessionTimeoutError)          │
  └─────────────────────────────────────────────────────────────────────┘
  │
  ▼
CAPTURE_PROMPT
  │  _raw_prompt = (child.after).strip()
  │  Build exact prompt regex from _raw_prompt, or fall back to generic
  ▼
SEND_COMMAND
  │  child.sendline(command)
  ▼
COLLECT_OUTPUT   (loop)
  │  expect_list: [ pager_pattern, prompt_re ]
  │    pager → child.send(" ") → continue
  │    prompt → accumulate child.before → break
  │    TIMEOUT → SessionTimeoutError
  ▼
LOGOUT
  │  child.sendline("exit")
  │  expect_list: [ login:, prompt_re ]   (timeout=session_timeout)
  │    login: → go to CLOSE (port is now at login state, good)
  │    prompt_re → send "exit" again → expect login: → go to CLOSE
  │    TIMEOUT → best-effort; go to CLOSE
  ▼
CLOSE (finally)
  │  child.close()
  │  port.close()
  ▼
DONE  → return _strip_credentials(raw_output, dev_pw)
```

---

## Prompt patterns

| Pattern | Regex | Notes |
|---|---|---|
| Login prompt | `r"login:\s*$"` case-insensitive | Also catches `"Login:"` |
| Device password | `r"Password:\s*$"` | Matches IOS and EdgeOS |
| Op-mode prompt | `r"[$#]\s*$"` multiline | Generic; replaced by exact prompt after first capture |
| Config-mode (EdgeOS) | `r"\[edit\]"` | Line containing `[edit]` |
| Config-mode (IOS) | `r"\(config"` | Prompt containing `(config` |
| Pager | `r"--More--|--- ?more ?---"` case-insensitive | |

The config-mode check runs before the generic `#` prompt check in the
`expect_list`, so a `#` prompt that is also a config prompt is caught correctly.

Order in the `expect_list` for `DISCOVER_STATE`:
```
[ login_re, config_edgeos_re, config_ios_re, op_prompt_re ]
```
If index is 0 → login. If index is 1 or 2 → config error. If index is 3 → op-mode.

---

## Error types (new)

| Name | When raised | Message |
|---|---|---|
| `ConfigModeError` | Console is in config mode (EdgeOS `[edit]#` or IOS `(config`) | `"Device <name> console is in config mode — a human must finish or discard the edit before Igor can run commands."` |

`ConfigModeError` derives from `IgorError` and is added to `errors.py`. `server.py`
already catches `IgorError`, so no server change is needed beyond the dispatch.

---

## Fake serial line for tests

Tests do not use a subprocess. Instead:

1. `os.openpty()` creates a master/slave pair of file descriptors.
2. A Python `threading.Thread` runs `_fake_console_thread(master_fd, state)` on
   the master side, scripting the prompt sequence based on the requested starting
   state (`"login"`, `"op-mode"`, or `"config"`).
3. `fdpexpect.fdspawn(slave_fd)` is passed to `usb_serial.run` as `spawn_fn` output
   (via the same injection point used by the Digi tests).

The injection point in `usb_serial.run` is a `fdspawn_fn` parameter (default
`fdpexpect.fdspawn`) that tests replace with a closure returning the pre-built
slave spawn. The port-open step is separately injectable via an `open_port_fn`
parameter (default opens a real `serial.Serial`).

For the missing-device and busy-device tests, `open_port_fn` raises
`serial.SerialException` with an appropriate message.

---

## Reuse from serial.py

`_require_env`, `_cleanup`, and `_strip_credentials` are **not** copied.
They are imported directly from `igor.transports.serial`:

```python
from igor.transports.serial import (
    _require_env,
    _cleanup,
    _strip_credentials,
)
```

This satisfies the brief's requirement to "reuse rather than copy" and means
fixes to those helpers propagate to both transports automatically.
