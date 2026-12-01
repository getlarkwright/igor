# Tasks: serial-readonly slice

Tasks are ordered so each one builds on the previous. Tests come before or alongside the code they cover. Each task lists the requirement criteria it satisfies.

---

## 1. Project skeleton

- [x] **1.1** Create `pyproject.toml` with `[project]` metadata, `python = ">=3.12"`, and dependency entries for `fastmcp`, `pexpect`, `pyyaml`, `telnetlib3`, and `pysnmp`. Add a `[project.scripts]` entry pointing to `src/igor/server.py`. *(no requirement — foundation)*
- [x] **1.2** Create empty package files: `src/igor/__init__.py`, `src/igor/transports/__init__.py`, `src/igor/fake/__init__.py`, `tests/__init__.py`. *(no requirement — foundation)*

---

## 2. Error types

- [x] **2.1** Write `src/igor/errors.py` defining `IgorError` and all subtypes from the design (`RefusedError`, `UnknownDeviceError`, `PortBlockedError`, `PortBusyError`, `SessionTimeoutError`, `MissingCredentialError`, `InventoryError`). Each stores a human-readable `message` string. *(design: Error types table)*

---

## 3. Allowlist — tests first

- [x] **3.1** Write `tests/test_allowlist.py` with test cases for:
  - every refused keyword from US-1 AC-4 (`configure`, `conf t`, `set`, `delete`, `commit`, `save`, `write`, `copy`, `erase`, `reload`, `reboot`, `clear`, `debug`, `shutdown`, `no `);
  - shell-escape patterns from US-1 AC-5 (`sudo`, `bash`, `sh`, `!`, backtick, `$(`);
  - chaining patterns from US-1 AC-6 (`;`, `&&`, `||`, newline);
  - allowed `show` forms from US-1 AC-1 and AC-2 (`show version`, `show interfaces | include up`, `show route | match 0.0.0.0`, `show ip bgp | no-more`);
  - disallowed pipe from US-1 AC-3 (`show interfaces | grep up`);
  - exact refusal message shape from US-1 AC-7.
  *(US-1 AC-1 through AC-7, US-7 AC-1 through AC-3)*

- [x] **3.2** Write `src/igor/allowlist.py` implementing `check(command: str) -> None` so all tests from 3.1 pass. *(US-1 AC-1 through AC-8)*

---

## 4. Device inventory — tests first

- [x] **4.1** Write `tests/test_devices.py` with test cases for:
  - loading a valid `devices.yaml` and returning a known device;
  - raising `UnknownDeviceError` for a name not in the file (US-2 AC-1);
  - raising `PortBlockedError` for a device on port 1 even if listed (US-2 AC-2);
  - `list_devices()` excludes port-1 devices (US-2 AC-3);
  - raising `InventoryError` when the file is absent (US-2 AC-4).

- [x] **4.2** Create `devices.yaml` with the demo EdgeRouter-4 on console port 9 of `digicm1`, and a commented-out example showing the required fields. *(US-2 AC-1 through AC-3)*

- [x] **4.3** Write `src/igor/devices.py` implementing `load(path)`, `get(name) -> DeviceRecord`, and `list_all() -> list[DeviceRecord]` so all tests from 4.1 pass. *(US-2 AC-1 through AC-4)*

---

## 5. Fake console

- [x] **5.1** Write `src/igor/fake/console.py` — a scripted pexpect-compatible process (or in-process thread) that emits:
  - Digi password prompt → accepts any input → device `login:` prompt;
  - device `login:` → accepts user → `Password:` prompt → accepts password → op-mode prompt;
  - op-mode prompt → accepts a `show ...` command → emits multi-page output with a `--More--` prompt between pages → emits final op-mode prompt;
  - `exit` at op-mode prompt → emits `login:`;
  - dummy credential values so no real env var is needed.
  *(US-7 AC-4, US-7 AC-5)*

---

## 6. Serial transport — tests first

- [x] **6.1** Write `tests/test_serial.py` using the fake console from 5.1 as the fixture. Include cases for:
  - normal command execution returns expected output (US-4 AC-1);
  - pager is consumed correctly when `--More--` appears (US-4 AC-2);
  - `exit` is sent and session closes normally (US-4 AC-3 through AC-5);
  - `PortBusyError` is raised when SSH connect fails at startup (US-3 AC-5, US-3 AC-6);
  - `SessionTimeoutError` is raised and cleanup runs for each wait-state timeout (US-4 AC-7, US-4 AC-8);
  - exception mid-session triggers cleanup (US-4 AC-6);
  - `MissingCredentialError` when an env var is absent (US-3 AC-7);
  - credentials never appear in returned output (US-5 AC-1, US-5 AC-2).
  *(US-7 AC-6)*

- [x] **6.2** Write `src/igor/transports/serial.py` implementing `run(device: DeviceRecord, command: str) -> str` with the pexpect state machine from the design so all tests from 6.1 pass. *(US-3 AC-1 through AC-7, US-4 AC-1 through AC-8, US-5 AC-1 through AC-3)*

---

## 7. MCP server — tests first

- [x] **7.1** Write `tests/test_server.py` with cases for:
  - `list_devices` returns the inventory (US-6 AC-1);
  - `run_show` with a refused command returns the refusal string without calling the transport (US-6 AC-2);
  - `run_show` with an unknown device returns an error string (US-2 AC-1 via server);
  - `run_show` success returns both `output` and `summary` fields (US-6 AC-3);
  - `run_show` with a transport error returns a populated `error` field without raising (US-6 AC-4).

- [x] **7.2** Write `src/igor/server.py` implementing `list_devices` and `run_show` with FastMCP over stdio so all tests from 7.1 pass. *(US-6 AC-1 through AC-5)*

---

## 8. Integration smoke test

- [x] **8.1** Write `tests/test_integration.py` that starts the fake console, calls `run_show` end-to-end through the server layer, and asserts the raw device output appears in the result. Uses dummy credentials only. *(US-5 AC-3, US-6 AC-3)*
