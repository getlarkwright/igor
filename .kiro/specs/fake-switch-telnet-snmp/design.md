# Design: fake-switch-telnet-snmp slice

---

## Modules

| Module | Responsibility |
|---|---|
| `src/igor/fake/switch.py` | `igor-fake-switch` entry point; runs Telnet and SNMP listeners in one process. |
| `src/igor/transports/telnet.py` | `run(device, command) -> str` — drives a telnetlib3 session. |
| `src/igor/transports/snmp.py` | `get(device, oid) -> str` and `walk(device, oid, row_limit) -> str` using pysnmp. |
| `src/igor/devices.py` *(extended)* | `DeviceRecord` gains `transport`, `telnet_host`, `telnet_port`, `snmp_host`, `snmp_port`. |
| `src/igor/server.py` *(extended)* | `run_show` dispatches on `device.transport`; adds `snmp_get` and `snmp_walk` tools. |
| `src/igor/errors.py` *(extended)* | Adds `SnmpError`. |

---

## DeviceRecord extension

`DeviceRecord` becomes a superset; unused fields default to empty string / 0 so the serial path needs no change.

```python
@dataclass(frozen=True)
class DeviceRecord:
    name:         str
    type:         str
    transport:    str         # "serial" | "telnet"
    # serial fields
    console_host: str = ""
    console_port: int = 0
    # telnet fields
    telnet_host:  str = ""
    telnet_port:  int = 0
    # snmp fields (independent of primary transport)
    snmp_host:    str = ""
    snmp_port:    int = 161
    description:  str = ""
```

`devices.py` already defaults `description`; the same pattern extends to the new optional fields. `load()` reads `transport` (required), then conditionally reads whichever fields the transport needs.

---

## devices.yaml new entry

```yaml
- name: fake-switch
  type: ios
  transport: telnet
  telnet_host: 127.0.0.1
  telnet_port: 2323
  snmp_host: 127.0.0.1
  snmp_port: 1161
  description: "Fake 2950-style switch — for demos and tests, no real hardware needed"
```

---

## Data flow: run_show with transport dispatch

```
MCP client
  │  run_show(device="fake-switch", command="show version")
  ▼
server.py: run_show()
  │  1. devices.get("fake-switch")     → DeviceRecord(transport="telnet", ...)
  │  2. allowlist.check(command)       → None or RefusedError
  │  3. dispatch on device.transport:
  │       "serial"  → serial.run(device, command)
  │       "telnet"  → telnet.run(device, command)
  │       other     → UnknownTransportError
  │  4. return { output, summary, error }
  ▼
MCP client
```

```
MCP client
  │  snmp_get(device="fake-switch", oid="1.3.6.1.2.1.1.1.0")
  ▼
server.py: snmp_get()
  │  1. devices.get("fake-switch")     → DeviceRecord
  │  2. snmp.get(device, oid)          → text string or SnmpError
  │  3. return { output, summary, error }
  ▼
MCP client
```

---

## Fake switch internals

The fake switch runs two concurrent servers in one process using `asyncio`:

```
igor-fake-switch (asyncio event loop)
  ├─ asyncio.start_server()   → TelnetServer  (127.0.0.1:2323)
  └─ snmp agent coroutine     → SnmpAgent     (127.0.0.1 UDP:1161)
```

### Telnet state machine (per connection)

```
CONNECTED
  │  send "Username: "
  ▼
WAIT_USERNAME
  │  read line
  ▼
WAIT_PASSWORD
  │  send "Password: "
  │  read line
  │  if user == "igor" and password == "igor" → AUTHENTICATED
  │  else → send "% Login invalid\r\n", close
  ▼
AUTHENTICATED / OP_PROMPT  (loop)
  │  send "\r\nOLDSW-2950> "
  │  read line (command)
  │  match command → emit response (with pager if >20 lines)
  │  "exit" or "quit" → close connection
  ▼
CLOSED
```

Pager: the response is split into slices of 20 lines. After each slice (except the last) the server sends `\r\n --More-- ` and reads one byte before continuing.

### Telnet I/O implementation

`asyncio.start_server` gives a plain TCP socket. The fake does not implement the full Telnet option negotiation protocol; it responds to any IAC sequences from the client by silently consuming them. telnetlib3 on the client side negotiates options on connect; the fake ignores option requests (sends no WILL/WONT) so telnetlib3 falls back to NVT mode, which is sufficient.

### SNMP agent implementation

**pysnmp's agent-side API (CommandResponder) is available but verbose.** A lighter alternative is the `snmp-agent` pattern using `asyncio` DatagramProtocol to decode incoming PDUs with pysnmp's codec and encode responses by hand. This keeps the dependency on pysnmp without pulling in pysnmp's full dispatcher/MIB compiler stack.

The design uses pysnmp's codec directly:

1. Receive a UDP datagram.
2. Decode with `pysnmp.proto.api.v2c.Message()`.
3. Check community; silently drop if not `public`.
4. If PDU type is `SetRequest` → reply with `notWritable` error.
5. If `GetRequest` or `GetNextRequest` → look up OID in the static table, build a `GetResponse` PDU, encode, send.

The static OID table is a plain `dict[str, tuple[str, Any]]` keyed by dotted OID string, mapping to `(asn1-type-name, value)`. This is straightforward to construct and test without a MIB compiler.

If during implementation pysnmp's codec proves awkward, `puresnmp` (pure-Python, no MIB compiler) is a viable drop-in for the agent decode/encode path; note it in an implementation comment.

---

## telnet.py state machine

```
START
  │  check env vars IGOR_TELNET_USER, IGOR_TELNET_PASSWORD
  │  → MissingCredentialError if absent
  ▼
CONNECT
  │  asyncio.open_connection(telnet_host, telnet_port) via telnetlib3
  │  → PortBusyError on ConnectionRefusedError / OSError
  ▼
WAIT_USERNAME_PROMPT
  │  read until "Username:"
  │  send IGOR_TELNET_USER + "\r\n"
  ▼
WAIT_PASSWORD_PROMPT
  │  read until "Password:"
  │  send IGOR_TELNET_PASSWORD + "\r\n"
  ▼
WAIT_OP_PROMPT
  │  read until op-mode prompt regex  (r">\s*$")
  │  send command + "\r\n"
  ▼
COLLECT_OUTPUT   (loop)
  │  read chunks
  │  if "--More--" in chunk → send " " → continue
  │  if op-prompt matched  → accumulate → break
  │  if timeout            → SessionTimeoutError
  ▼
LOGOUT
  │  send "exit\r\n"
  │  drain / close writer
  ▼
DONE  → return raw output string
```

**Cleanup path**: any exception after CONNECT closes the telnetlib3 writer before re-raising.

The function is a synchronous public API wrapping `asyncio.run()` so callers (server.py, tests) do not need to manage an event loop. Tests inject an `open_connection_fn` parameter (same pattern as serial's `spawn_fn`) to substitute the fake switch connection.

---

## snmp.py API

```python
def get(device: DeviceRecord, oid: str) -> str: ...
def walk(device: DeviceRecord, oid: str, *, row_limit: int = 100) -> str: ...
# No `set` function — by construction (US-4 AC-8)
```

Both functions are synchronous and use pysnmp's `hlapi` (high-level API) with `UdpTransportTarget`. Community string comes from `IGOR_SNMP_COMMUNITY`.

`walk` issues GETNEXT in a loop, stopping when the returned OID no longer starts with the base OID or when `row_limit` is reached.

---

## Error types (additions to errors.py)

| Name | When raised | What the caller sees |
|---|---|---|
| `SnmpError` | SNMP agent error, timeout, or noSuchObject | `"SNMP error on <device>: <reason>"` |
| `UnknownTransportError` | `device.transport` is not `serial` or `telnet` | `"Unknown transport: <value>"` |

Both derive from `IgorError`. `server.py` catches them the same way it catches all `IgorError` subclasses.

---

## Console script entry point

`pyproject.toml` gains:

```toml
[project.scripts]
igor = "igor.server:main"
igor-fake-switch = "igor.fake.switch:main"
```

`fake/switch.py:main()` accepts `--telnet-port` and `--snmp-port` CLI arguments (defaults 2323 and 1161), binds to `127.0.0.1` only, and runs the asyncio event loop until SIGINT or SIGTERM.

---

## Test fixture pattern

Tests that need the fake switch start it in-process on ephemeral ports:

```python
@pytest.fixture
def fake_switch(unused_tcp_port, unused_udp_port):
    server = FakeSwitchServer(telnet_port=unused_tcp_port, snmp_port=unused_udp_port)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    yield server
    server.stop()
```

`FakeSwitchServer` wraps the asyncio event loop in a background thread so pytest (synchronous) can control it. The Telnet transport tests inject the ephemeral port via a custom `DeviceRecord`; the SNMP tests do the same.
