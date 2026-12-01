# Requirements: serial-readonly slice

This slice covers the read-only gate, device inventory, serial transport through the Digi CM 32, the MCP tools `list_devices` and `run_show`, and the test coverage rules.

---

## US-1 Read-only gate

As a network engineer using Igor, I want every command blocked before it touches the wire if it could change a device, so that Igor cannot cause an outage.

### Acceptance criteria

1. WHEN a CLI command starts with `show` and contains no pipe characters, THEN THE SYSTEM SHALL pass `allowlist.check()` and allow the command to proceed.
2. WHEN a CLI command starts with `show` and is followed by one or more of `| match`, `| include`, or `| no-more` and nothing else, THEN THE SYSTEM SHALL pass `allowlist.check()`.
3. WHEN a CLI command starts with `show` and contains any pipe operator not in `{match, include, no-more}`, THEN THE SYSTEM SHALL refuse the command before opening any connection.
4. WHEN a CLI command starts with any of `configure`, `conf t`, `set`, `delete`, `commit`, `save`, `write`, `copy`, `erase`, `reload`, `reboot`, `clear`, `debug`, `shutdown`, or matches the pattern `no `, THEN THE SYSTEM SHALL refuse before opening any connection.
5. WHEN a CLI command contains any of `sudo`, `bash`, `sh`, `!`, a backtick, or `$(`, THEN THE SYSTEM SHALL refuse before opening any connection.
6. WHEN a CLI command contains `;`, `&&`, `||`, or a newline character, THEN THE SYSTEM SHALL refuse before opening any connection.
7. WHEN `allowlist.check()` refuses a command, THEN THE SYSTEM SHALL return a string of the form `Refused: "<token>" changes the device. Igor is read-only.` where `<token>` is the specific keyword or pattern that triggered the refusal.
8. WHEN `allowlist.check()` refuses a command, THEN THE SYSTEM SHALL NOT open any connection, attempt the command a second time, or suggest an alternative that achieves the same change.

---

## US-2 Device inventory

As a network engineer, I want Igor to contact only devices I have explicitly listed, so that it cannot accidentally reach production or unintended gear.

### Acceptance criteria

1. WHEN a request names a device not present in `devices.yaml`, THEN THE SYSTEM SHALL refuse with an error naming the unknown device and SHALL NOT open any connection.
2. WHEN `devices.yaml` lists a device whose console port maps to TCP 7001 (Digi port 1), THEN THE SYSTEM SHALL refuse any connection attempt to that device, regardless of its listing.
3. WHEN `list_devices` is called, THEN THE SYSTEM SHALL return the names and connection details of every device in `devices.yaml` whose port is not 1.
4. IF `devices.yaml` is absent or cannot be parsed, THEN THE SYSTEM SHALL start but return an error on any tool call that requires a device.

---

## US-3 Serial transport — connection

As a network engineer, I want Igor to open console sessions exactly the way a human technician does, so that the Digi CM 32 is not damaged or wedged.

### Acceptance criteria

1. WHEN Igor opens a serial session to port N on the Digi, THEN THE SYSTEM SHALL invoke the system `ssh` binary with `-p 700N` and the options `-oKexAlgorithms=+diffie-hellman-group1-sha1 -oHostKeyAlgorithms=+ssh-rsa -oPubkeyAcceptedAlgorithms=+ssh-rsa`.
2. WHEN the Digi presents its password prompt, THEN THE SYSTEM SHALL send the value of the `IGOR_DIGI_PASSWORD` environment variable.
3. WHEN the device presents a login prompt, THEN THE SYSTEM SHALL send the value of `IGOR_DEVICE_USER`, then wait for a password prompt, then send `IGOR_DEVICE_PASSWORD`.
4. WHEN the device presents a prompt indicating it is in operational mode (e.g. a `$` or `#` shell prompt), THEN THE SYSTEM SHALL consider the session established and proceed to run the command.
5. IF the port is already in use and the SSH connection is refused or times out at connection time, THEN THE SYSTEM SHALL return `"port busy"` and stop without retrying.
6. WHEN any attempt to connect to a console port fails, THEN THE SYSTEM SHALL NOT retry the connection.
7. WHEN Igor cannot read `IGOR_DIGI_PASSWORD`, `IGOR_DEVICE_USER`, or `IGOR_DEVICE_PASSWORD` from the environment, THEN THE SYSTEM SHALL return an error naming the missing variable and SHALL NOT open any connection.

---

## US-4 Serial transport — command execution and logout

As a network engineer, I want Igor to run exactly one command per session and always log out cleanly, so that the port is freed for the next caller.

### Acceptance criteria

1. WHEN the session is established, THEN THE SYSTEM SHALL send the single allowed command and collect all output until the device prompt reappears.
2. WHEN the device pauses output with a `--More--` or equivalent pager prompt, THEN THE SYSTEM SHALL send a space character to advance one page, until the device prompt reappears.
3. WHEN all output has been collected, THEN THE SYSTEM SHALL send `exit` to log out of the device before closing the SSH session.
4. WHEN the logout `exit` command returns a `login:` prompt, THEN THE SYSTEM SHALL close the SSH session without sending any further input.
5. WHEN the session ends normally, THEN THE SYSTEM SHALL close the pexpect child process.
6. IF the session raises an exception at any point after the SSH connection is open, THEN THE SYSTEM SHALL send `exit` only when the device is at its op-mode prompt (never at a `login:` or password prompt, where `exit` would be read as a username and start failed logins), wait briefly for the prompt to clear, and close the pexpect child process before propagating the error.
7. IF a pexpect timeout occurs waiting for any expected prompt, THEN THE SYSTEM SHALL treat it as an error, clean up as in criterion 6, and return an error message describing which prompt timed out.
8. WHEN a session ends (normally or by error), THEN THE SYSTEM SHALL NOT leave the pexpect child process running.

---

## US-5 Serial transport — credential and output hygiene

As a network engineer, I want credentials kept out of logs and output, so that secrets are not accidentally exposed.

### Acceptance criteria

1. WHEN Igor sends a password to the Digi or to the device, THEN THE SYSTEM SHALL NOT log, print, or include that value in any tool response or error message.
2. WHEN Igor returns device output to the caller, THEN THE SYSTEM SHALL NOT include the password prompt lines or the echoed credential in that output.
3. WHEN Igor returns the result of `run_show`, THEN THE SYSTEM SHALL include the raw device output exactly as received (minus credential lines), so a human can verify the answer.

---

## US-6 MCP tools

As an AI agent (or Kiro), I want well-defined MCP tools over stdio so that I can query Igor programmatically.

### Acceptance criteria

1. WHEN the MCP server starts, THEN THE SYSTEM SHALL expose a `list_devices` tool that returns the inventory from `devices.yaml` (excluding port-1 devices).
2. WHEN `run_show` is called with a device name and a command string, THEN THE SYSTEM SHALL run `allowlist.check()` first; IF the check fails, THEN THE SYSTEM SHALL return the refusal string without touching the device.
3. WHEN `run_show` is called with a valid device and a passing command, THEN THE SYSTEM SHALL open a serial session, run the command, collect the output, log out, and return a result object containing both a plain-text summary and the raw device output.
4. WHEN `run_show` returns an error (port busy, timeout, missing credential, unknown device), THEN THE SYSTEM SHALL include a human-readable error message in the response and SHALL NOT raise an unhandled exception to the MCP layer.
5. WHEN the MCP server is started, THEN THE SYSTEM SHALL use the FastMCP stdio transport.

---

## US-7 Test coverage

As a developer, I want automated tests for every refusal pattern and for the serial transport logic, so that regressions are caught without hardware.

### Acceptance criteria

1. WHEN `tests/test_allowlist.py` is run, THEN THE SYSTEM SHALL have at least one test case for each refused keyword and pattern listed in US-1 criteria 4, 5, and 6.
2. WHEN `tests/test_allowlist.py` is run, THEN THE SYSTEM SHALL have test cases confirming that all allowed `show` forms in US-1 criteria 1 and 2 pass.
3. WHEN `tests/test_allowlist.py` is run, THEN THE SYSTEM SHALL have a test case verifying the exact refusal message shape from US-1 criterion 7.
4. WHEN the serial transport tests are run, THEN THE SYSTEM SHALL use a scripted fake console (no real Digi or device hardware) that emulates the prompt sequence: Digi password prompt → device login prompt → device password prompt → op-mode prompt → pager prompt (optional) → op-mode prompt after command → `login:` after `exit`.
5. WHEN the fake console is used in tests, THEN THE SYSTEM SHALL NOT require any environment variable containing a real credential; test fixtures SHALL supply their own dummy values.
6. WHEN serial transport tests are run, THEN THE SYSTEM SHALL include cases for: normal command execution, pager pagination, port-busy failure, timeout at each wait point, and cleanup-on-error.
