---
inclusion: always
---
# Igor: tech

## Stack

- Python 3.12, packaged with `pyproject.toml`, source under `src/igor/`.
- MCP Python SDK (FastMCP), stdio transport.
- Serial console: the system `ssh` client driven by `pexpect`. The Digi CM 32 only offers SHA-1 era crypto (`diffie-hellman-group1-sha1` key exchange, `ssh-rsa`/`ssh-dss` host keys). Paramiko and asyncssh refuse it by default, so we pass explicit `-oKexAlgorithms=+diffie-hellman-group1-sha1 -oHostKeyAlgorithms=+ssh-rsa -oPubkeyAcceptedAlgorithms=+ssh-rsa` to `ssh` for this one host.
- Telnet: `telnetlib3` (the stdlib `telnetlib` is gone in Python 3.13).
- SNMP: `pysnmp`, v2c, GET / GETNEXT / WALK only.
- Tests: `pytest`. The fake switch doubles as the test fixture.

## Layout

```
src/igor/
  server.py          MCP tools: list_devices, run_show, snmp_get, snmp_walk
  allowlist.py       the read-only gate (see safety.md)
  devices.py         device inventory loaded from devices.yaml
  transports/
    serial.py        Digi CM 32 console sessions
    telnet.py
    snmp.py
  fake/
    switch.py        fake old switch (Telnet + SNMP) for demos and tests
tests/
```

## How the Digi console works

- Serial port N is `ssh -p 700N <digi>`. The Digi asks for its own password, then you get the device's console.
- A session left open keeps that port busy until the Digi's idle timeout. Always log out of the device and close the session, even after an error.
- EdgeOS: after login you are in op mode. Sending `exit` there logs you out, which is what we want at the end. Don't send pager keys (`q`) at a `login:` prompt.

## Credentials

Read from environment variables at run time (`IGOR_DIGI_PASSWORD`, `IGOR_DEVICE_USER`, `IGOR_DEVICE_PASSWORD`, `IGOR_SNMP_COMMUNITY`). The operator fills them from their own secrets store. They never go in the repo, logs, tool output or test fixtures.
