# Requirements: usb-serial slice

This slice adds a `usb-serial` transport for devices whose console port is wired
directly to the machine running Igor via a USB serial adapter (e.g. `/dev/ttyUSB0`).
It reuses the allowlist gate, the device inventory, and the existing session-state
logic from the serial-readonly slice. The key difference is that there is no Digi
console server: Igor opens the port directly and sends one carriage return to
discover what state the console is already in.

---

## US-8 USB serial transport — port lifecycle

As a network engineer, I want Igor to open a USB serial port the way a technician
connects a console cable, so that the adapter is released every time and other
tools can use it immediately after.

### Acceptance criteria

1. WHEN Igor opens a session on a `usb-serial` device, THEN THE SYSTEM SHALL open
   the serial device path (`serial_device`) with pyserial at `baud` baud, 8 data
   bits, no parity, 1 stop bit, and no hardware or software flow control.
2. WHEN the serial port path does not exist on the filesystem, THEN THE SYSTEM
   SHALL raise `PortBusyError` with a message that names the missing path and SHALL
   NOT retry.
3. WHEN the serial port path exists but cannot be opened (e.g. another process holds
   it), THEN THE SYSTEM SHALL raise `PortBusyError` with a message that names the
   path and reason and SHALL NOT retry.
4. WHEN the session ends normally or by error, THEN THE SYSTEM SHALL close the
   serial port in a `finally` block so the port is always released.
5. WHEN Igor cannot read `IGOR_DEVICE_USER` or `IGOR_DEVICE_PASSWORD` from the
   environment, THEN THE SYSTEM SHALL raise `MissingCredentialError` naming the
   missing variable and SHALL NOT open the port.

---

## US-9 USB serial transport — console state discovery

As a network engineer, I want Igor to handle a console that was left in any state
by the previous user, so that it does not send a command blindly to a session that
may be half-way through something.

### Acceptance criteria

1. WHEN the serial port is opened, THEN THE SYSTEM SHALL send one carriage return
   and wait up to `session_timeout` seconds for a recognisable prompt.
2. WHEN the response to the carriage return contains a login prompt (matches
   `login:` case-insensitively), THEN THE SYSTEM SHALL proceed to the login flow
   (US-10 AC-1).
3. WHEN the response to the carriage return contains an op-mode prompt (a line
   ending with `$` or `#` that does NOT match the config-mode pattern), THEN THE
   SYSTEM SHALL skip login and run the command directly (US-11 AC-1).
4. WHEN the response to the carriage return contains a config-mode prompt (EdgeOS:
   a line containing `[edit]` followed by a `#` prompt; IOS: a prompt containing
   `(config`), THEN THE SYSTEM SHALL NOT send any command, SHALL NOT send `exit` or
   `exit discard`, and SHALL return a `ConfigModeError` with the message
   `"Device <name> console is in config mode — a human must finish or discard the
   edit before Igor can run commands."`.
5. IF no recognisable prompt arrives after one retry of the carriage return within
   `session_timeout` seconds, THEN THE SYSTEM SHALL raise `SessionTimeoutError`
   with a message naming the device path and baud rate and suggesting that the
   operator check the cable and baud setting.
6. WHEN the state-discovery carriage return is sent, THEN THE SYSTEM SHALL NOT log
   or echo it in a way that would transmit a username or credential to the device.

---

## US-10 USB serial transport — login flow

As a network engineer, I want Igor to log in to a device that presents a login
prompt, exactly as it does through the Digi, so there is one consistent behaviour
regardless of how the console cable is connected.

### Acceptance criteria

1. WHEN the console is at a login prompt, THEN THE SYSTEM SHALL send the value of
   `IGOR_DEVICE_USER`, then expect a `Password:` prompt, then send
   `IGOR_DEVICE_PASSWORD`.
2. WHEN the device presents an op-mode prompt after the password, THEN THE SYSTEM
   SHALL consider the session established.
3. IF pexpect times out waiting for the password prompt or the post-login op-mode
   prompt, THEN THE SYSTEM SHALL raise `SessionTimeoutError` naming which prompt
   was missed and SHALL clean up as in US-8 AC-4.

---

## US-11 USB serial transport — command execution and logout

As a network engineer, I want Igor to run exactly one command per USB serial
session and always log out cleanly, so that the console is returned to a clean
state for the next caller.

### Acceptance criteria

1. WHEN the session is established (login completed or op-mode prompt already
   present), THEN THE SYSTEM SHALL send the single allowed command and collect all
   output until the device prompt reappears.
2. WHEN the device pauses output with a `--More--` or equivalent pager prompt,
   THEN THE SYSTEM SHALL send a space character to advance one page, until the
   device prompt reappears.
3. WHEN all output has been collected, THEN THE SYSTEM SHALL send `exit` and expect
   either a `login:` prompt or the op-mode prompt.
4. WHEN the logout `exit` returns a `login:` prompt, THEN THE SYSTEM SHALL close
   the port without sending further input.
5. WHEN the logout `exit` returns an op-mode prompt (device did not log out on the
   first `exit`), THEN THE SYSTEM SHALL send `exit` again and expect `login:`.
6. IF pexpect times out waiting for any expected prompt during command execution or
   logout, THEN THE SYSTEM SHALL raise `SessionTimeoutError`, clean up, and close
   the port.
7. WHEN a session ends (normally or by error), THEN THE SYSTEM SHALL NOT leave the
   serial port open.

---

## US-12 USB serial transport — credential and output hygiene

As a network engineer, I want credentials kept out of logs and output for USB serial
sessions exactly as for Digi sessions.

### Acceptance criteria

1. WHEN Igor sends a password to the device, THEN THE SYSTEM SHALL NOT log, print,
   or include that value in any tool response or error message.
2. WHEN Igor returns device output to the caller, THEN THE SYSTEM SHALL NOT include
   the password prompt lines or the echoed credential in that output.
3. WHEN Igor returns the result of `run_show` for a `usb-serial` device, THEN THE
   SYSTEM SHALL include the raw device output exactly as received (minus credential
   lines).

---

## US-13 USB serial transport — device inventory fields

As a network engineer, I want to describe a USB serial device in `devices.yaml`
with the same schema style as other transports.

### Acceptance criteria

1. WHEN `devices.yaml` contains an entry with `transport: usb-serial`, THEN THE
   SYSTEM SHALL read the `serial_device` field (a filesystem path string) and the
   `baud` field (an integer, default `115200`).
2. WHEN `baud` is omitted from a `usb-serial` device entry, THEN THE SYSTEM SHALL
   default to `115200`.
3. WHEN `serial_device` is absent from a `usb-serial` entry, THEN THE SYSTEM SHALL
   raise `InventoryError` on load naming the missing field and device.

---

## US-14 USB serial transport — test coverage

As a developer, I want automated tests for the USB serial transport that require no
hardware, so regressions are caught in CI.

### Acceptance criteria

1. WHEN the USB serial transport tests are run, THEN THE SYSTEM SHALL use
   `os.openpty()` to create a fake serial line driven by a scripted thread, with no
   real hardware or real serial port needed.
2. WHEN the fake serial line is used, THEN THE SYSTEM SHALL cover the following
   starting states: login prompt, op-mode prompt already present, config-mode
   prompt present.
3. WHEN the fake serial line is used, THEN THE SYSTEM SHALL cover: normal command
   execution, pager pagination, missing device path, busy device path, timeout
   during state discovery, timeout during command collection, and config-mode
   rejection.
4. WHEN USB serial transport tests are run, THEN THE SYSTEM SHALL NOT require any
   real environment variable; test fixtures SHALL supply dummy values.
5. WHEN USB serial transport tests verify credential hygiene, THEN THE SYSTEM SHALL
   confirm that password values do not appear in returned output or error messages.
