# Tasks: fake-switch-telnet-snmp slice

Tasks are ordered so each one builds on the previous. Tests come before or alongside the code they cover. Each task lists the requirement criteria it satisfies.

---

## 1. Extend error types and DeviceRecord

- [x] **1.1** Add `SnmpError` and `UnknownTransportError` to `src/igor/errors.py`, both deriving from `IgorError`. *(design: Error types)*
- [x] **1.2** Extend `DeviceRecord` in `src/igor/devices.py` to add `transport: str`, `telnet_host: str = ""`, `telnet_port: int = 0`, `snmp_host: str = ""`, `snmp_port: int = 161`. Update `load()` to read these fields; existing entries without them default correctly. *(US-5 AC-1, US-5 AC-2, US-5 AC-3)*
- [x] **1.3** Write tests in `tests/test_devices.py` (new cases only) verifying: a `transport: telnet` entry populates `telnet_host`/`telnet_port`; a `transport: serial` entry still loads correctly; an entry with `snmp_host`/`snmp_port` exposes those fields. *(US-5 AC-1 through AC-3)*

---

## 2. Update devices.yaml

- [x] **2.1** Add a `transport` field to the existing `er4` entry (`transport: serial`) so the schema is consistent. *(US-5 AC-1)*
- [x] **2.2** Add the `fake-switch` entry to `devices.yaml` with `transport: telnet`, `telnet_host: 127.0.0.1`, `telnet_port: 2323`, `snmp_host: 127.0.0.1`, `snmp_port: 1161`. *(US-7 AC-1, US-7 AC-2)*

---

## 3. Fake switch — Telnet server

- [x] **3.1** Write `tests/test_fake_switch.py` with a `fake_switch` fixture that starts `FakeSwitchServer` on ephemeral ports. Add test cases for: credential acceptance (US-1 AC-3), credential rejection (US-1 AC-4), each named `show` command response (US-1 AC-5 through AC-10), unknown show command (US-1 AC-11), non-show command (US-1 AC-12), and pager flow (US-1 AC-13). *(US-8 AC-6)*
- [x] **3.2** Write `src/igor/fake/switch.py` implementing the Telnet state machine, the per-command response strings, and pager logic (20-line chunks, ` --More-- `, single-byte wait). Tests from 3.1 must pass. *(US-1 AC-1 through AC-15)*

---

## 4. Fake switch — SNMP agent

- [x] **4.1** Add SNMP test cases to `tests/test_fake_switch.py`: `sysDescr` GET (US-2 AC-2), `sysName` GET (US-2 AC-3), `sysUpTime` GET (US-2 AC-4), `ifDescr` WALK (US-2 AC-5), `ifAdminStatus` for Fa0/12 (US-2 AC-6), `ifOperStatus` for Fa0/12 == 2 (US-2 AC-7), `ifInErrors` for Fa0/12 non-zero (US-2 AC-8), wrong-community drop (US-2 AC-9), SET returns `notWritable` (US-2 AC-10). *(US-8 AC-6)*
- [x] **4.2** Add the SNMP agent coroutine to `src/igor/fake/switch.py`. Use pysnmp's codec directly to decode PDUs and build responses from the static OID table. Tests from 4.1 must pass. *(US-2 AC-1 through AC-11)*
- [x] **4.3** Confirm `main()` in `switch.py` runs both Telnet and SNMP listeners in a single `asyncio` event loop, honours `--telnet-port` and `--snmp-port` CLI flags, and exits cleanly on SIGINT/SIGTERM. *(US-1 AC-15, US-2 AC-11, US-2 AC-12)*
- [x] **4.4** Add `igor-fake-switch = "igor.fake.switch:main"` to `[project.scripts]` in `pyproject.toml`. *(US-1 AC-1, US-2 AC-1)*

---

## 5. Telnet transport — tests first

- [x] **5.1** Write `tests/test_telnet_transport.py` using the `fake_switch` fixture. Include cases for: normal command execution returns expected output (US-3 AC-5), pager pagination (US-3 AC-6), clean logout (US-3 AC-7), `PortBusyError` when connection is refused (US-3 AC-9), `SessionTimeoutError` on prompt timeout (US-3 AC-10), cleanup on exception (US-3 AC-8), `MissingCredentialError` when env vars are absent (US-3 AC-4), credentials absent from returned output (US-3 AC-12). *(US-8 AC-5)*
- [x] **5.2** Write `src/igor/transports/telnet.py` implementing `run(device, command, *, open_connection_fn=None) -> str` with the telnetlib3-based state machine. Tests from 5.1 must pass. *(US-3 AC-1 through AC-12)*

---

## 6. SNMP transport — tests first

- [x] **6.1** Write `tests/test_snmp_transport.py` using the `fake_switch` fixture. Include cases for: successful `snmp.get()` (US-4 AC-2), successful `snmp.walk()` (US-4 AC-3), walk truncation at `row_limit` (US-4 AC-4), `SnmpError` on `noSuchObject` (US-4 AC-5), `SnmpError` on other error status (US-4 AC-6), `SnmpError` on timeout (US-4 AC-7), `MissingCredentialError` when `IGOR_SNMP_COMMUNITY` is absent (US-4 AC-1), and `AttributeError` when calling `snmp.set()` (US-4 AC-8). *(US-8 AC-3, US-8 AC-4)*
- [x] **6.2** Write `src/igor/transports/snmp.py` implementing `get()` and `walk()` using pysnmp hlapi. No `set` function. Tests from 6.1 must pass. *(US-4 AC-1 through AC-8)*

---

## 7. Transport dispatch in server.py

- [x] **7.1** Write `tests/test_dispatch.py` with cases proving: `run_show` on a `transport == "serial"` device calls `serial.run` (mock the transport); `run_show` on a `transport == "telnet"` device calls `telnet.run`; `run_show` with an unknown transport value returns an error dict. *(US-5 AC-4, US-5 AC-5, US-5 AC-6, US-8 AC-8)*
- [x] **7.2** Update `server.py: run_show()` to dispatch on `device.transport` and import `telnet.run`. Add `UnknownTransportError` to the catch block. Tests from 7.1 must pass. *(US-5 AC-4 through AC-6)*

---

## 8. New MCP tools: snmp_get and snmp_walk

- [x] **8.1** Add test cases to `tests/test_server.py` for: `snmp_get` success (US-6 AC-5), `snmp_get` unknown device (US-6 AC-3), `snmp_get` transport error (US-6 AC-4), `snmp_walk` success (US-6 AC-5), `snmp_walk` with explicit `row_limit` (US-6 AC-2). *(US-8 AC-7)*
- [x] **8.2** Add `snmp_get(device_name, oid)` and `snmp_walk(device_name, oid, row_limit=100)` tools to `src/igor/server.py`. Catch `IgorError` and return structured dicts. Tests from 8.1 must pass. *(US-6 AC-1 through AC-5)*

---

## 9. Integration smoke test

- [x] **9.1** Add an end-to-end case to `tests/test_integration.py` that starts the fake switch, calls `run_show("fake-switch", "show version")` through the full server layer, and asserts the OLDSW-2950 banner appears in the output. Uses a `DeviceRecord` pointing at the ephemeral fixture port; no real credentials required. *(US-1 AC-5, US-3 AC-5, US-6 AC-3)*
- [x] **9.2** Add an end-to-end case that calls `snmp_get("fake-switch", "1.3.6.1.2.1.1.5.0")` through the server layer and asserts `OLDSW-2950` appears in the output. *(US-2 AC-3, US-6 AC-5)*
