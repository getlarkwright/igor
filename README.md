# Igor

Igor is an MCP server that lets an AI agent read old network gear the way a network tech does: through a serial console server, over Telnet, and over SNMP v2c. It is read-only by design — an allowlist in code blocks any command that would change a device.

Built for Kiroween 2026 (Frankenstein category). License: Apache-2.0.

---

## Try it in 2 minutes

You need Python 3.12+ and git.

```bash
git clone https://github.com/jamesdmurphy/igor.git
cd igor
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
igor-fake-switch                 # starts fake Telnet switch on 127.0.0.1:2323
                                 # and fake SNMP agent on 127.0.0.1:1161
```

In a second terminal, point your MCP client at Igor. For Kiro, add this to `.kiro/settings/mcp.json`:

```json
{
  "mcpServers": {
    "igor": {
      "command": "igor",
      "args": [],
      "env": {
        "IGOR_TELNET_USER": "igor",
        "IGOR_TELNET_PASSWORD": "igor",
        "IGOR_SNMP_COMMUNITY": "public"
      }
    }
  }
}
```

Then ask the agent: *"What is wrong with Fa0/12 on OLDSW-2950?"* The fake switch has a port-security violation baked in, so there is a real answer to find.

The fake switch does not need any hardware or credentials beyond what is shown above. Everything in the demo runs locally.

---

## What Igor can and cannot do

**Can do**

- Run any `show` command on a device over serial console, Telnet, or SNMP GET/WALK.
- Pipe output through `| include`, `| match`, or `| no-more`.
- Answer SNMP GET and GETNEXT.

**Cannot do — refused before anything touches the wire**

The gate in `src/igor/allowlist.py` checks every command before a connection is opened. These are always refused:

- `configure`, `conf t` — configuration mode
- `set`, `delete`, `commit`, `save` — EdgeOS write operations
- `write`, `copy`, `erase` — IOS write operations
- `reload`, `reboot` — restarts
- `clear`, `debug`, `shutdown`, `no ...` — state-changing IOS commands
- Shell escapes: `sudo`, `bash`, `sh`, `!`, backticks, `$(`
- Command chaining: `;`, `&&`, `||`, newlines, or any pipe not in the allowed list
- SNMP SET — refused at the protocol layer; the agent never constructs a SET PDU

A refused command returns a plain-English explanation naming the rule it hit, for example:

```
Refused: "configure" changes the device. Igor is read-only.
```

Igor never tries the refused command another way.

---

## How it's built

**Kiro steering files** (`.kiro/steering/`) define the product, the safety rules, and the stack in three short Markdown files. Kiro reads them on every run, so every generated change knows the constraints.

**Two specs** (`.kiro/specs/`) describe the two main features — the serial console transport and the fake switch — as requirements, design, and task lists. Kiro used these to generate the initial implementation; a human reviewed each diff before it was committed.

**Git history** shows every Kiro session and every human review fix as separate commits, so a judge can follow the full build sequence.

**The fake switch** (`src/igor/fake/switch.py`) runs a Cisco IOS 12.1 (2950-style) Telnet server and a raw SNMPv2c UDP agent in a single asyncio event loop. It has a port-security violation baked into Fa0/12 — err-disabled, violation count 1, last source MAC 00ab.cdef.1234 — with consistent output across `show interfaces`, `show port-security`, `show errdisable recovery`, `show interfaces status err-disabled`, `show logging`, and `show running-config`. It accepts case-insensitive commands and the common `Fa` abbreviation for `FastEthernet`. Unknown `show` commands return the IOS caret-style error:

```
% Invalid input detected at '^' marker.
```

---

## Transports

| Transport | How it works | Notes |
|-----------|-------------|-------|
| Serial console | SSH into a Digi CM 32 console server, then interact with the device console | The Digi only supports legacy crypto (`diffie-hellman-group1-sha1`, `ssh-rsa`). Igor passes the right `-o` flags to the system `ssh` client. |
| Telnet | `telnetlib3` async client | Used for switches and routers that have no console server. |
| SNMP v2c | `pysnmp` GET and WALK | SET is refused before any packet is sent. |

Credentials come from environment variables at run time (`IGOR_DIGI_PASSWORD`, `IGOR_DEVICE_USER`, `IGOR_DEVICE_PASSWORD`, `IGOR_SNMP_COMMUNITY`). They never appear in the repo, logs, or tool output.

---

## Running the tests

```bash
pip install -e .
pytest
```

The fake switch is the test fixture for Telnet and SNMP tests. No hardware or external services are needed.
