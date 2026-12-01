# Design: serial-readonly slice

---

## Modules

| Module | Responsibility |
|---|---|
| `src/igor/server.py` | FastMCP server; exposes `list_devices` and `run_show` tools over stdio. |
| `src/igor/allowlist.py` | `check(command) -> None` — raises `RefusedError` if the command is not permitted. |
| `src/igor/devices.py` | Loads `devices.yaml`, validates it, filters out port-1 devices, exposes `get(name)`. |
| `src/igor/transports/serial.py` | Opens a pexpect session to the Digi, drives the prompt state machine, returns raw output. |

---

## Data flow: MCP call → device → back

```
MCP client
  │  run_show(device="er4", command="show interfaces")
  ▼
server.py: run_show()
  │  1. devices.get("er4")          → DeviceRecord or error
  │  2. allowlist.check(command)    → None or RefusedError → return refusal string
  │  3. serial.run(device, command) → raw output string or transport error
  │  4. build result dict:
  │       { "output": <raw>, "summary": <plain text>, "error": null }
  ▼
MCP client
```

A `RefusedError` from step 2 short-circuits steps 3 and 4; the refusal string is returned as the tool result, not raised as an exception. Transport errors from step 3 populate `result["error"]` and leave `result["output"]` empty.

---

## pexpect state machine for a console session

Each state names the string `pexpect` waits for before moving to the next state. Timeouts at any state are an error; cleanup always runs.

```
START
  │
  │  spawn: ssh -p 700N -oKexAlgorithms=... <digi_host>
  ▼
WAIT_DIGI_PASSWORD
  │  expect: "password:"   (case-insensitive)
  │  send:   IGOR_DIGI_PASSWORD
  ▼
WAIT_DEVICE_LOGIN
  │  expect: "login:"
  │  send:   IGOR_DEVICE_USER
  ▼
WAIT_DEVICE_PASSWORD
  │  expect: "Password:"   (case-insensitive)
  │  send:   IGOR_DEVICE_PASSWORD
  ▼
WAIT_OP_PROMPT
  │  expect: device op-mode prompt regex  (e.g. r"\$\s*$" or r"#\s*$")
  │  send:   the allowed command
  ▼
COLLECT_OUTPUT   (loop)
  │  expect_list: [ pager_pattern, op_prompt_pattern ]
  │  if pager matched → send " " (space) → stay in COLLECT_OUTPUT
  │  if op_prompt matched → accumulate output → exit loop
  ▼
LOGOUT
  │  send:  "exit"
  │  expect_list: [ "login:", op_prompt_pattern ]
  │  if "login:" → SSH session is now closed by Digi → go to CLOSE
  │  if op_prompt → send "exit" again → expect "login:" → go to CLOSE
  ▼
CLOSE
  │  child.close()
  ▼
DONE  → return raw output string
```

**Cleanup path** (any state → CLOSE): if an exception or timeout fires, the handler sends `exit` with a short timeout (best-effort), then calls `child.close(force=True)`.

---

## Error types

| Name | When raised | What the caller sees |
|---|---|---|
| `RefusedError` | `allowlist.check()` rejects the command | `Refused: "<token>" changes the device. Igor is read-only.` |
| `UnknownDeviceError` | device name not in `devices.yaml` | `"Unknown device: <name>"` |
| `PortBlockedError` | device maps to port 1 / TCP 7001 | `"Port 1 is not available."` |
| `PortBusyError` | SSH connect refused or timeout before WAIT_DIGI_PASSWORD | `"port busy"` |
| `SessionTimeoutError` | pexpect timeout in any state | `"Timeout waiting for <state_name> prompt."` |
| `MissingCredentialError` | env var absent at session open time | `"Missing required environment variable: <VAR_NAME>"` |
| `InventoryError` | `devices.yaml` absent or unparseable | `"Could not load device inventory: <reason>"` |

All error types derive from a common `IgorError` base. `server.py` catches `IgorError` and returns its message as `result["error"]`; it never lets one propagate to FastMCP as an unhandled exception.

---

## How a refusal is returned to the agent

`allowlist.check()` raises `RefusedError` synchronously before `serial.run()` is called. `server.py` catches it and returns:

```json
{
  "output": "",
  "summary": "Refused: \"configure\" changes the device. Igor is read-only.",
  "error": "Refused: \"configure\" changes the device. Igor is read-only."
}
```

The MCP tool call itself succeeds (no MCP-level error); the refusal is in the payload so the agent can read it and explain it to the user.
