# Requirements: fake-switch-telnet-snmp slice

This slice adds a fake old switch for demos and tests, Telnet and SNMP transports, two new MCP tools (`snmp_get`, `snmp_walk`), and the dispatch logic that selects a transport from `devices.yaml`.

---

## US-1 Fake switch — Telnet persona

As a network engineer (or judge), I want to Telnet into a fake 2000s-era IOS switch so that I can try Igor without needing real hardware.

### Acceptance criteria

1. WHEN `igor-fake-switch` is run, THEN THE SYSTEM SHALL start a Telnet listener on `127.0.0.1:2323`.
2. WHEN a client connects over Telnet, THEN THE SYSTEM SHALL present a `Username:` prompt, then a `Password:` prompt, then the op-mode prompt `OLDSW-2950>`.
3. WHEN the client sends the username `igor` and the password `igor`, THEN THE SYSTEM SHALL accept them and show the op-mode prompt.
4. WHEN the client sends any other credential pair, THEN THE SYSTEM SHALL send `% Login invalid` and close the connection.
5. WHEN the client sends `show version`, THEN THE SYSTEM SHALL return a plausible IOS 12.1 version banner that names the switch `OLDSW-2950` and the platform `WS-C2950-24`.
6. WHEN the client sends `show interfaces status`, THEN THE SYSTEM SHALL return a table with at least 24 FastEthernet ports, where `Fa0/12` shows `err-disabled` in the Status column and all other ports show `connected` or `notconnect`.
7. WHEN the client sends `show ip interface brief`, THEN THE SYSTEM SHALL return a table with a VLAN 1 interface at `192.168.1.1/24` and `FastEthernet0/12` down/down.
8. WHEN the client sends `show logging`, THEN THE SYSTEM SHALL return a syslog buffer that includes at least one line naming `FastEthernet0/12`, `port-security violation`, and `err-disabled`.
9. WHEN the client sends `show mac address-table`, THEN THE SYSTEM SHALL return a MAC address table with entries on several ports (not Fa0/12).
10. WHEN the client sends `show running-config`, THEN THE SYSTEM SHALL return a configuration listing that includes `port-security maximum 1` and `port-security violation shutdown` on interface `FastEthernet0/12`, with any passwords replaced by `<removed>`.
11. WHEN the client sends any `show` command not listed above, THEN THE SYSTEM SHALL return `% Invalid input detected`.
12. WHEN the client sends a command that does not start with `show`, THEN THE SYSTEM SHALL return `% This system is read-only. Use show commands only.`
13. WHEN output for a command exceeds twenty lines, THEN THE SYSTEM SHALL pause after each twentieth line and send ` --More-- `, wait for a single keypress, and continue.
14. WHEN the client sends `exit` or `quit` at the op-mode prompt, THEN THE SYSTEM SHALL close the connection.
15. WHEN `igor-fake-switch` is started without arguments, THEN THE SYSTEM SHALL bind Telnet to `127.0.0.1` port `2323`; WHEN started with `--telnet-port <N>`, THEN THE SYSTEM SHALL use port `N` instead.

---

## US-2 Fake switch — SNMP persona

As a network engineer (or judge), I want the fake switch to answer SNMP v2c queries so that I can verify Igor's SNMP tools without real hardware.

### Acceptance criteria

1. WHEN `igor-fake-switch` is run, THEN THE SYSTEM SHALL start an SNMP v2c listener on `127.0.0.1` UDP port `1161`.
2. WHEN an SNMP GET for `sysDescr.0` (1.3.6.1.2.1.1.1.0) arrives with community `public`, THEN THE SYSTEM SHALL return a string identifying the platform as `OLDSW-2950`.
3. WHEN an SNMP GET for `sysName.0` (1.3.6.1.2.1.1.5.0) arrives with community `public`, THEN THE SYSTEM SHALL return `OLDSW-2950`.
4. WHEN an SNMP GET for `sysUpTime.0` (1.3.6.1.2.1.1.3.0) arrives with community `public`, THEN THE SYSTEM SHALL return a non-zero timetick value.
5. WHEN an SNMP GETNEXT or WALK is initiated for `ifDescr` (1.3.6.1.2.1.2.2.1.2), THEN THE SYSTEM SHALL return interface names `Fa0/1` through `Fa0/24` consistent with the Telnet story.
6. WHEN an SNMP GETNEXT or WALK is initiated for `ifAdminStatus` (1.3.6.1.2.1.2.2.1.7), THEN THE SYSTEM SHALL return `1` (up) for all interfaces including `Fa0/12`.
7. WHEN an SNMP GETNEXT or WALK is initiated for `ifOperStatus` (1.3.6.1.2.1.2.2.1.8), THEN THE SYSTEM SHALL return `2` (down) for interface index 12 (`Fa0/12`) and `1` (up) for all others.
8. WHEN an SNMP GETNEXT or WALK is initiated for `ifInErrors` (1.3.6.1.2.1.2.2.1.14), THEN THE SYSTEM SHALL return a non-zero value for `Fa0/12` and zero for all others.
9. WHEN an SNMP request arrives with any community string other than `public`, THEN THE SYSTEM SHALL silently discard the request (standard v2c behaviour).
10. WHEN an SNMP SET request arrives for any OID, THEN THE SYSTEM SHALL return a `notWritable` error response.
11. WHEN `igor-fake-switch` is started with `--snmp-port <N>`, THEN THE SYSTEM SHALL bind SNMP to UDP port `N` instead of `1161`.
12. WHEN `igor-fake-switch` is run, THEN THE SYSTEM SHALL start both the Telnet and SNMP listeners in the same process and block until interrupted (Ctrl-C / SIGTERM causes a clean shutdown).

---

## US-3 Telnet transport

As a network engineer, I want Igor to log in to a device over Telnet, run one allowed show command, and log out cleanly, with the same read-only guarantee as the serial transport.

### Acceptance criteria

1. WHEN `telnet.run()` is called, THEN THE SYSTEM SHALL pass the command to `allowlist.check()` before opening any connection; IF the check fails, THEN THE SYSTEM SHALL raise `RefusedError` without connecting.
2. WHEN `telnet.run()` opens a connection, THEN THE SYSTEM SHALL use the host and port from `DeviceRecord.telnet_host` and `DeviceRecord.telnet_port`.
3. WHEN the device presents a `Username:` prompt, THEN THE SYSTEM SHALL send the value of `IGOR_TELNET_USER`; WHEN it presents a `Password:` prompt, THEN THE SYSTEM SHALL send `IGOR_TELNET_PASSWORD`.
4. WHEN `IGOR_TELNET_USER` or `IGOR_TELNET_PASSWORD` is absent from the environment, THEN THE SYSTEM SHALL raise `MissingCredentialError` before opening any connection.
5. WHEN the device presents the op-mode prompt, THEN THE SYSTEM SHALL send the command and collect all output until the prompt reappears.
6. WHEN the device pauses with ` --More-- `, THEN THE SYSTEM SHALL send a space character and continue collecting.
7. WHEN all output has been collected, THEN THE SYSTEM SHALL send `exit` and wait for the connection to close or the socket to be shut down by the server.
8. WHEN any error or exception occurs after the connection is open, THEN THE SYSTEM SHALL close the telnetlib3 connection before propagating the error.
9. WHEN `telnet.run()` cannot connect (connection refused, timeout), THEN THE SYSTEM SHALL raise `PortBusyError`.
10. WHEN `telnet.run()` times out waiting for a prompt, THEN THE SYSTEM SHALL raise `SessionTimeoutError` and close the connection.
11. WHEN the session ends (normally or on error), THEN THE SYSTEM SHALL NOT leave an open socket or background coroutine.
12. WHEN `telnet.run()` returns, THEN THE SYSTEM SHALL NOT include the values of `IGOR_TELNET_USER` or `IGOR_TELNET_PASSWORD` in the returned output string.

---

## US-4 SNMP transport

As a network engineer, I want Igor to query a device over SNMP v2c with the same read-only guarantee, so that I can retrieve OID data safely.

### Acceptance criteria

1. WHEN `snmp.get()` or `snmp.walk()` is called, THEN THE SYSTEM SHALL use `IGOR_SNMP_COMMUNITY` from the environment; IF the variable is absent, THEN THE SYSTEM SHALL raise `MissingCredentialError` without sending any packet.
2. WHEN `snmp.get()` is called with a valid OID, THEN THE SYSTEM SHALL send a single SNMPv2c GET request and return the response as a plain-text string of the form `<OID> = <type>: <value>`.
3. WHEN `snmp.walk()` is called with a base OID, THEN THE SYSTEM SHALL issue GETNEXT requests and collect rows until the OID leaves the subtree, then return them as one plain-text string, one row per line.
4. WHEN `snmp.walk()` has collected `row_limit` rows and the walk is not finished, THEN THE SYSTEM SHALL stop and append a `... (truncated at <N> rows)` line.
5. WHEN the SNMP agent returns `noSuchObject` or `noSuchInstance` for a GET, THEN THE SYSTEM SHALL raise `SnmpError` with a message describing the missing OID.
6. WHEN the SNMP agent returns an error status for any other reason, THEN THE SYSTEM SHALL raise `SnmpError` with the error status name.
7. WHEN `snmp.get()` or `snmp.walk()` times out (no response after retries), THEN THE SYSTEM SHALL raise `SnmpError` with a timeout message.
8. There is no code path in `snmp.py` that constructs or sends an SNMP SET PDU; a test confirms this by asserting that calling `snmp.set()` raises `AttributeError` (the function does not exist).

---

## US-5 Transport dispatch

As an AI agent, I want `run_show` to automatically use the right transport for each device so that I do not need to know whether the device is behind a console server or on Telnet.

### Acceptance criteria

1. WHEN `DeviceRecord` is constructed from a `devices.yaml` entry that has `transport: serial`, THEN the record SHALL have `transport == "serial"` and `console_host`, `console_port` populated.
2. WHEN `DeviceRecord` is constructed from an entry with `transport: telnet`, THEN the record SHALL have `transport == "telnet"` and `telnet_host`, `telnet_port` populated; `console_host` and `console_port` SHALL be empty/zero.
3. WHEN `DeviceRecord` is constructed from an entry that specifies `snmp_host` and `snmp_port`, THEN the record SHALL expose `snmp_host` and `snmp_port` regardless of the primary transport.
4. WHEN `run_show` is called on a device with `transport == "serial"`, THEN THE SYSTEM SHALL call `serial.run()`.
5. WHEN `run_show` is called on a device with `transport == "telnet"`, THEN THE SYSTEM SHALL call `telnet.run()`.
6. WHEN `run_show` is called on a device whose `transport` value is neither `serial` nor `telnet`, THEN THE SYSTEM SHALL return an error naming the unknown transport.

---

## US-6 New MCP tools: snmp_get and snmp_walk

As an AI agent, I want `snmp_get` and `snmp_walk` MCP tools so that I can query SNMP data from a device.

### Acceptance criteria

1. WHEN `snmp_get` is called with a device name and an OID string, THEN THE SYSTEM SHALL run `allowlist.check_snmp("get")` (which always passes) and call `snmp.get(device, oid)`.
2. WHEN `snmp_walk` is called with a device name, an OID string, and an optional `row_limit` (default 100), THEN THE SYSTEM SHALL call `snmp.walk(device, oid, row_limit=row_limit)`.
3. WHEN either tool is called with an unknown device, THEN THE SYSTEM SHALL return an error dict with a populated `error` field and SHALL NOT send any SNMP packet.
4. WHEN either tool catches an `IgorError`, THEN THE SYSTEM SHALL return a structured dict `{output, summary, error}` without raising to the MCP layer.
5. WHEN either tool succeeds, THEN THE SYSTEM SHALL return `{output: <text>, summary: <one-line description>, error: null}`.

---

## US-7 devices.yaml — fake-switch entry

As a developer or judge, I want `devices.yaml` to include a ready-to-use fake-switch entry so that Igor works out of the box with the fake switch.

### Acceptance criteria

1. WHEN `devices.yaml` is loaded, THEN THE SYSTEM SHALL include an entry named `fake-switch` with `transport: telnet`, `telnet_host: 127.0.0.1`, `telnet_port: 2323`, `snmp_host: 127.0.0.1`, `snmp_port: 1161`, and a human-readable description.
2. WHEN `list_devices` is called after loading the default `devices.yaml`, THEN the `fake-switch` entry SHALL appear in the result.

---

## US-8 Test coverage

As a developer, I want automated tests for the fake switch, both transports, the new tools, and every SNMP refusal, so that all logic is covered without real hardware.

### Acceptance criteria

1. WHEN tests for the Telnet transport run, THEN THE SYSTEM SHALL start the fake switch on a random free port for each test, using it as the fixture in place of a real device.
2. WHEN tests for the SNMP transport run, THEN THE SYSTEM SHALL start the fake switch SNMP listener on a random free UDP port for each test.
3. WHEN `tests/test_snmp_transport.py` runs, THEN THE SYSTEM SHALL include a test that attempts to call `snmp.set()` and asserts that `AttributeError` is raised (US-4 AC-8).
4. WHEN `tests/test_snmp_transport.py` runs, THEN THE SYSTEM SHALL include tests for: successful GET, successful WALK, WALK truncation at `row_limit`, `noSuchObject` response, and timeout.
5. WHEN `tests/test_telnet_transport.py` runs, THEN THE SYSTEM SHALL include tests for: normal command execution, pager pagination, `PortBusyError` on refused connection, `SessionTimeoutError`, error cleanup, and missing credentials.
6. WHEN `tests/test_fake_switch.py` runs, THEN THE SYSTEM SHALL cover each `show` command response (US-1 AC-5 through AC-10), the invalid-credential rejection (US-1 AC-4), the pager flow (US-1 AC-13), and the SNMP SET refusal (US-2 AC-10).
7. WHEN `tests/test_server.py` runs, THEN THE SYSTEM SHALL include cases for `snmp_get` and `snmp_walk` success, unknown device, and transport error (US-6 AC-3 through AC-5).
8. WHEN `tests/test_dispatch.py` runs, THEN THE SYSTEM SHALL include cases proving `run_show` calls `serial.run` for `transport == "serial"` and `telnet.run` for `transport == "telnet"` (US-5 AC-4 and AC-5).
