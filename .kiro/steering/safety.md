---
inclusion: always
---
# Igor: safety (read this before touching any transport)

Igor is read-only. This file is the rule, and `src/igor/allowlist.py` is the code that enforces it. If the two ever disagree, the stricter one wins and the other gets fixed.

## The gate

A command reaches a device only if `allowlist.check()` says yes. The check runs before any connection is opened.

Allowed:
- CLI commands that start with `show` (EdgeOS and IOS style), with only these pipes: `| match`, `| include`, `| no-more`.
- SNMP GET, GETNEXT and WALK.

Always refused, before anything touches the wire:
- `configure`, `conf t`, `set`, `delete`, `commit`, `save`, `write`, `copy`, `erase`, `reload`, `reboot`, `clear`, `debug`, `shutdown`, `no ...`
- Anything that escapes to a shell: `sudo`, `bash`, `sh`, `!`, backticks, `$(`
- Chaining: `;`, `&&`, `||`, newlines, or any pipe not listed above
- SNMP SET, always

## How a refusal looks

Igor returns a clear refusal that names the rule it hit, for example: `Refused: "configure" changes the device. Igor is read-only.` It never tries the same change another way, and the agent should tell the human what a person could change by hand instead.

## Devices

- Only devices listed in `devices.yaml` can be reached. Adding a device is a human decision.
- Never point Igor at console port 1 (TCP 7001, the lab's backbone router) or at any production device.

## The console server is fragile

- Never open raw TCP connections to the console ports, and never retry in a loop. Repeated raw connects have hung the Digi before.
- One session per port. If the port is busy, report "port busy" and stop.
- Always log out and close the session, including on errors and timeouts.

## Tests

Every refused pattern above has a test in `tests/test_allowlist.py`. A change to the allowlist without a matching test change is a bug.
