---
inclusion: always
---
# Igor: product

Igor lets an AI agent read old network gear the way a network tech does: through a serial console server, over Telnet and over SNMP. It runs as an MCP server, so Kiro or any MCP client can use it.

## Who it's for

Network engineers who still run gear with no API. A lot of real networks have switches and routers that only offer a console port, Telnet and SNMP v2c. Those are the boxes that break at 2 AM, and today's AI tools can't touch them.

## What it does

- Logs in to a device through a Digi CM 32 console server (SSH to the console port), runs read-only commands, and logs out every time.
- Reads devices over Telnet and over SNMP v2c (GET and WALK only).
- Answers in plain words and shows the device output it used, so a human can check the answer.
- Ships a fake old switch, so anyone (including judges) can try Igor without hardware.

## What it never does

Igor never changes a device. See `safety.md`. When the agent asks for a change, Igor refuses and says why. That refusal is part of the product, not an error.

## Demo target

The spare EdgeRouter-4 on console port 9 of digicm1 (TCP 7009). It carries no traffic. Nothing else in the lab is a target unless it's added to the device allowlist on purpose.
