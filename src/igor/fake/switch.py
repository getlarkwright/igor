"""Fake 2950-style switch — Telnet + SNMP for demos and tests.

Both servers run in a single asyncio event loop. ``FakeSwitchServer`` wraps
the loop in a background thread so synchronous test fixtures can control it.

Usage as a standalone process::

    igor-fake-switch [--telnet-port N] [--snmp-port N]

Default Telnet port: 2323 (127.0.0.1 only).
Default SNMP port: 1161 UDP (127.0.0.1 only).

Telnet credentials: username "igor", password "igor".
SNMP community: "public".

Design notes
------------
* Telnet: asyncio.start_server on plain TCP.  The state machine handles IAC
  option bytes from the client by discarding them so telnetlib3 falls back to
  NVT mode without the fake needing to implement full option negotiation.
* SNMP: a raw asyncio DatagramProtocol.  We decode PDUs using pysnmp's codec
  (pysnmp.proto.api.v2c) and encode responses by hand, avoiding the full
  dispatcher/MIB-compiler stack.  SET requests return notWritable per US-2 AC-10.
"""
from __future__ import annotations

import argparse
import asyncio
import signal
import struct
from typing import Any

# ---------------------------------------------------------------------------
# Telnet command responses
# ---------------------------------------------------------------------------

_VERSION_OUTPUT = """\

Cisco Internetwork Operating System Software
IOS (tm) C2950 Software (C2950-I6Q4L2-M), Version 12.1(22)EA14, RELEASE SOFTWARE (fc1)
Copyright (c) 1986-2010 by cisco Systems, Inc.
Compiled Tue 26-Oct-10 20:52 by nchandra

ROM: Bootstrap program is C2950 boot loader

OLDSW-2950 uptime is 3 years, 14 weeks, 2 days, 11 hours, 7 minutes
System returned to ROM by power-on
System image file is "flash:c2950-i6q4l2-mz.121-22.EA14.bin"

cisco WS-C2950-24 (RC32300) processor (revision H0) with 20039K bytes of memory.
Processor board ID FHK0916W0CJ
Last reset from system-reset
Running Standard Image

24 FastEthernet/IEEE 802.3 interface(s)

63488K bytes of flash-simulated non-volatile configuration memory.
Base ethernet MAC Address: 00:1A:2B:3C:4D:5E
Motherboard assembly number: 73-5781-09
Power supply part number: 34-0965-01
Motherboard serial number: FOC09160ADZ
Power supply serial number: DAB0916BAFD
Model revision number: H0
Motherboard revision number: B0
Model number: WS-C2950-24
System serial number: FHK0916W0CJ
Configuration register is 0xF
"""

# Build interfaces-status table (Fa0/1 through Fa0/24, Fa0/12 err-disabled)
def _build_intf_status() -> str:
    lines = ["", "Port      Name               Status       Vlan       Duplex  Speed Type",
             "-" * 72]
    for i in range(1, 25):
        name = f"Fa0/{i:<3}"
        if i == 12:
            status = "err-disabled"
            vlan = "1"
        elif i % 4 == 0:
            status = "notconnect"
            vlan = "1"
        else:
            status = "connected"
            vlan = "1"
        lines.append(f"{name:<10}                   {status:<13}{vlan:<11}a-full  a-100 10/100BaseTX")
    return "\n".join(lines) + "\n"


_INTF_STATUS_OUTPUT = _build_intf_status()


def _build_ip_brief() -> str:
    lines = ["", "Interface                  IP-Address      OK? Method Status                Protocol",
             "Vlan1                      192.168.1.1     YES NVRAM  up                    up      "]
    for i in range(1, 25):
        name = f"FastEthernet0/{i}"
        if i == 12:
            status = "administratively down"
            proto = "down"
        else:
            status = "up"
            proto = "up"
        lines.append(f"{name:<27}unassigned      YES unset  {status:<22}{proto}")
    return "\n".join(lines) + "\n"


_IP_BRIEF_OUTPUT = _build_ip_brief()

_LOGGING_OUTPUT = """\

Syslog logging: enabled (0 messages dropped, 0 messages rate-limited,
                0 flushes, 0 overruns, xml disabled, filtering disabled)

No Active Message Discriminator.

No Inactive Message Discriminator.

    Console logging: disabled
    Monitor logging: level debugging, 0 messages logged, xml disabled,
                     filtering disabled
    Buffer logging:  level debugging, 23 messages logged, xml disabled,
                    filtering disabled
    Logging Exception size (4096 bytes)
    Count and timestamp logging messages: disabled
    Persistent logging: disabled

No active filter modules.

    Trap logging: level informational, 47 message lines logged
        Logging to 192.168.1.254  (udp port 514, audit disabled,
              link up), 23 message lines logged,
              xml disabled, filtering disabled

Log Buffer (4096 bytes):
*Mar  1 00:00:12.003: %LINEPROTO-5-UPDOWN: Line protocol on Interface Vlan1, changed state to up
*Mar  1 00:14:38.117: %PM-4-ERR_DISABLE: psecure-violation error detected on Fa0/12, putting Fa0/12 in err-disable state
*Mar  1 00:14:38.121: %PORT_SECURITY-2-PSECURE_VIOLATION: Security violation occurred, caused by MAC address 00ab.cdef.1234 on port FastEthernet0/12.
*Mar  1 00:14:38.125: %LINEPROTO-5-UPDOWN: Line protocol on Interface FastEthernet0/12, changed state to down
*Mar  1 00:14:38.129: %LINK-3-UPDOWN: Interface FastEthernet0/12, changed state to down
"""

_MAC_TABLE_OUTPUT = """\

          Mac Address Table
-------------------------------------------

Vlan    Mac Address       Type        Ports
----    -----------       --------    -----
   1    0010.aabb.0001    DYNAMIC     Fa0/1
   1    0010.aabb.0002    DYNAMIC     Fa0/2
   1    0010.aabb.0003    DYNAMIC     Fa0/3
   1    0010.aabb.0005    DYNAMIC     Fa0/5
   1    0010.aabb.0007    DYNAMIC     Fa0/7
   1    0010.aabb.0009    DYNAMIC     Fa0/9
   1    0010.aabb.0011    DYNAMIC     Fa0/11
   1    0010.aabb.0013    DYNAMIC     Fa0/13
   1    0010.aabb.0015    DYNAMIC     Fa0/15
   1    0010.aabb.0018    DYNAMIC     Fa0/18
   1    0010.aabb.0020    DYNAMIC     Fa0/20
   1    0010.aabb.0022    DYNAMIC     Fa0/22
   1    0010.aabb.0024    DYNAMIC     Fa0/24
Total Mac Addresses for this criterion: 13
"""

_RUNNING_CONFIG_OUTPUT = """\

Building configuration...

Current configuration : 2847 bytes
!
version 12.1
no service pad
service timestamps debug uptime
service timestamps log uptime
no service password-encryption
!
hostname OLDSW-2950
!
enable password <removed>
!
!
spanning-tree mode pvst
no spanning-tree optimize bpdu transmission
spanning-tree extend system-id
!
interface FastEthernet0/1
 spanning-tree portfast
!
interface FastEthernet0/2
 spanning-tree portfast
!
interface FastEthernet0/3
 spanning-tree portfast
!
interface FastEthernet0/4
 spanning-tree portfast
!
interface FastEthernet0/5
 spanning-tree portfast
!
interface FastEthernet0/6
 spanning-tree portfast
!
interface FastEthernet0/7
 spanning-tree portfast
!
interface FastEthernet0/8
 spanning-tree portfast
!
interface FastEthernet0/9
 spanning-tree portfast
!
interface FastEthernet0/10
 spanning-tree portfast
!
interface FastEthernet0/11
 spanning-tree portfast
!
interface FastEthernet0/12
 switchport mode access
 switchport port-security maximum 1
 switchport port-security violation shutdown
 switchport port-security
 spanning-tree portfast
!
interface FastEthernet0/13
 spanning-tree portfast
!
interface FastEthernet0/14
 spanning-tree portfast
!
interface FastEthernet0/15
 spanning-tree portfast
!
interface FastEthernet0/16
 spanning-tree portfast
!
interface FastEthernet0/17
 spanning-tree portfast
!
interface FastEthernet0/18
 spanning-tree portfast
!
interface FastEthernet0/19
 spanning-tree portfast
!
interface FastEthernet0/20
 spanning-tree portfast
!
interface FastEthernet0/21
 spanning-tree portfast
!
interface FastEthernet0/22
 spanning-tree portfast
!
interface FastEthernet0/23
 spanning-tree portfast
!
interface FastEthernet0/24
 spanning-tree portfast
!
interface Vlan1
 ip address 192.168.1.1 255.255.255.0
 no ip route-cache
!
ip default-gateway 192.168.1.254
no ip http server
!
snmp-server community public RO
snmp-server location Server Room
snmp-server contact admin@example.com
!
line con 0
line vty 0 4
 password <removed>
 login
!
end
"""

_INTF_FA0_12_OUTPUT = """\

FastEthernet0/12 is down, line protocol is down (err-disabled)
  Hardware is Fast Ethernet, address is 001a.2b3c.4d0c (bia 001a.2b3c.4d0c)
  MTU 1500 bytes, BW 10000 Kbit/sec, DLY 1000 usec,
     reliability 255/255, txload 1/255, rxload 1/255
  Encapsulation ARPA, loopback not set
  Keepalive set (10 sec)
  Auto-duplex, Auto-speed, media type is 10/100BaseTX
  input flow-control is off, output flow-control is unsupported
  ARP type: ARPA, ARP Timeout 04:00:00
  Last input never, output never, output hang never
  Last clearing of "show interface" counters never
  Input queue: 0/75/0/0 (size/max/drops/flushes); Total output drops: 0
  Queueing strategy: fifo
  Output queue: 0/40 (size/max)
  5 minute input rate 0 bits/sec, 0 packets/sec
  5 minute output rate 0 bits/sec, 0 packets/sec
     0 packets input, 0 bytes, 0 no buffer
     Received 0 broadcasts (0 multicast)
     0 runts, 0 giants, 0 throttles
     42 input errors, 0 CRC, 0 frame, 0 overrun, 0 ignored
     0 watchdog, 0 multicast, 0 pause input
     0 packets output, 0 bytes, 0 underruns
     0 output errors, 0 collisions, 2 interface resets
     0 unknown protocol drops
     0 babbles, 0 late collision, 0 deferred
     0 lost carrier, 0 no carrier, 0 pause output
     0 output buffer failures, 0 output buffers swapped out
"""

_INTF_FA0_12_STATUS_OUTPUT = """\

Port      Name               Status       Vlan       Duplex  Speed Type
Fa0/12                       err-disabled 1          auto    auto  10/100BaseTX
"""

_PORT_SECURITY_OUTPUT = """\

Secure Port  MaxSecureAddr  CurrentAddr  SecurityViolation  Security Action
                (Count)       (Count)          (Count)
---------------------------------------------------------------------------
   Fa0/12              1            1                  1         Shutdown
---------------------------------------------------------------------------
Total Addresses in System (excluding one mac per port)     : 0
Max Addresses limit in System (excluding one mac per port) : 1024
"""

_PORT_SECURITY_INTF_OUTPUT = """\

Port Security              : Enabled
Port Status                : Secure-shutdown
Violation Mode             : Shutdown
Aging Time                 : 0 mins
Aging Type                 : Absolute
SecureStatic Address Aging : Disabled
Maximum MAC Addresses      : 1
Total MAC Addresses        : 1
Configured MAC Addresses   : 0
Sticky MAC Addresses       : 0
Last Source Address:Vlan   : 00ab.cdef.1234:1
Security Violation Count   : 1
"""

_ERRDISABLE_RECOVERY_OUTPUT = """\

ErrDisable Reason            Timer Status   Timer Interval
-----------------            -------------- --------------
arp-inspection               Disabled        300
bpduguard                    Disabled        300
channel-misconfig (STP)      Disabled        300
dhcp-rate-limit              Disabled        300
dtp-flap                     Disabled        300
gbic-invalid                 Disabled        300
inline-power                 Disabled        300
l2ptguard                    Disabled        300
link-flap                    Disabled        300
mac-limit                    Disabled        300
loopback                     Disabled        300
pagp-flap                    Disabled        300
port-mode-failure            Disabled        300
pppoe-ia-rate-limit          Disabled        300
psecure-violation            Disabled        300
security-violation           Disabled        300
sfp-config-mismatch          Disabled        300
small-frame                  Disabled        300
storm-control                Disabled        300
udld                         Disabled        300
vmps                         Disabled        300
"""

_INTF_STATUS_ERR_DISABLED_OUTPUT = """\

Port      Name               Status       Reason               Err-disabled Vlans
Fa0/12                       err-disabled psecure-violation
"""

_CDP_NEIGHBORS_OUTPUT = """\
Capability Codes: R - Router, T - Trans Bridge, B - Source Route Bridge
                  S - Switch, H - Host, I - IGMP, r - Repeater

Device ID        Local Intrfce     Holdtme    Capability  Platform  Port ID
CORE-SW-3750     Fas 0/23          139          S I       WS-C3750  Fas 0/1
CORE-SW-3750     Fas 0/24          139          S I       WS-C3750  Fas 0/2
"""

_SHOW_COMMANDS: dict[str, str] = {
    "show version": _VERSION_OUTPUT,
    "show interfaces status": _INTF_STATUS_OUTPUT,
    "show ip interface brief": _IP_BRIEF_OUTPUT,
    "show logging": _LOGGING_OUTPUT,
    "show mac address-table": _MAC_TABLE_OUTPUT,
    "show running-config": _RUNNING_CONFIG_OUTPUT,
    "show port-security": _PORT_SECURITY_OUTPUT,
    "show port-security interface fastethernet0/12": _PORT_SECURITY_INTF_OUTPUT,
    "show port-security interface fa0/12": _PORT_SECURITY_INTF_OUTPUT,
    "show errdisable recovery": _ERRDISABLE_RECOVERY_OUTPUT,
    "show interfaces status err-disabled": _INTF_STATUS_ERR_DISABLED_OUTPUT,
    "show cdp neighbors": _CDP_NEIGHBORS_OUTPUT,
}


def _normalise_intf(cmd: str) -> str:
    """Expand Fa/fa abbreviations to FastEthernet for command matching."""
    import re
    return re.sub(r"\bfa(\d)", r"fastethernet\1", cmd, flags=re.IGNORECASE)


def _lookup_show_command(cmd_stripped: str) -> str | None:
    """Return the canned response for *cmd_stripped*, or None if unknown.

    Matching is case-insensitive and expands ``Fa<n>`` to ``FastEthernet<n>``
    before lookup.  A handful of commands are computed at call time (show clock).
    """
    import datetime

    normalised = _normalise_intf(cmd_stripped).lower()

    # Dynamic commands first
    if normalised == "show clock":
        now = datetime.datetime.now()
        return f"\n{now.strftime('%H:%M:%S.000')} UTC {now.strftime('%a %b %d %Y')}\n"

    # show interfaces <intf>  (no trailing "status") → full interface detail
    if normalised in (
        "show interfaces fastethernet0/12",
        "show interface fastethernet0/12",
    ):
        return _INTF_FA0_12_OUTPUT

    # show interfaces <intf> status
    if normalised in (
        "show interfaces fastethernet0/12 status",
        "show interface fastethernet0/12 status",
    ):
        return _INTF_FA0_12_STATUS_OUTPUT

    return _SHOW_COMMANDS.get(normalised)

# ---------------------------------------------------------------------------
# Telnet IAC handling helpers
# ---------------------------------------------------------------------------

_IAC = 0xFF
_WILL = 0xFB
_WONT = 0xFC
_DO = 0xFD
_DONT = 0xFE
_SB = 0xFA
_SE = 0xF0


def _strip_iac(data: bytes) -> bytes:
    """Strip Telnet IAC option negotiation sequences from *data*."""
    out = bytearray()
    i = 0
    while i < len(data):
        if data[i] == _IAC:
            if i + 1 < len(data):
                cmd = data[i + 1]
                if cmd in (_WILL, _WONT, _DO, _DONT):
                    i += 3  # IAC cmd opt
                    continue
                elif cmd == _IAC:
                    out.append(0xFF)
                    i += 2
                    continue
                elif cmd == _SB:
                    # sub-negotiation: skip until IAC SE
                    j = i + 2
                    while j < len(data) - 1:
                        if data[j] == _IAC and data[j + 1] == _SE:
                            j += 2
                            break
                        j += 1
                    i = j
                    continue
                else:
                    i += 2
                    continue
            else:
                i += 1
                continue
        else:
            out.append(data[i])
            i += 1
    return bytes(out)


# ---------------------------------------------------------------------------
# Telnet connection handler
# ---------------------------------------------------------------------------

_PROMPT = b"\r\nOLDSW-2950> "
_PAGE_SIZE = 20


async def _handle_telnet_client(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """State machine for one Telnet client connection."""

    async def send(data: bytes) -> None:
        writer.write(data)
        await writer.drain()

    async def recv_line(timeout: float = 30.0) -> str:
        """Read until CR or LF, stripping IAC bytes and control chars.

        A CR+LF pair counts as a single line ending: when CR is seen, any
        immediately following LF is consumed and discarded so it does not
        appear as an empty second line to the next recv_line call.
        """
        buf = b""
        try:
            async with asyncio.timeout(timeout):
                while True:
                    ch = await reader.read(1)
                    if not ch:
                        return buf.decode(errors="replace").strip()
                    ch_stripped = _strip_iac(ch)
                    if ch_stripped == b"\r":
                        # Peek at the next byte; swallow it if it is LF.
                        try:
                            async with asyncio.timeout(0.1):
                                next_ch = await reader.read(1)
                            next_stripped = _strip_iac(next_ch)
                            if next_stripped != b"\n" and next_stripped:
                                # Not a LF — put it back by prepending to buf
                                buf += next_stripped
                        except TimeoutError:
                            pass  # no byte arrived; lone CR is fine
                        return buf.decode(errors="replace").strip()
                    if ch_stripped == b"\n":
                        return buf.decode(errors="replace").strip()
                    if ch_stripped:
                        buf += ch_stripped
        except TimeoutError:
            return buf.decode(errors="replace").strip()

    async def recv_byte(timeout: float = 30.0) -> bytes:
        try:
            async with asyncio.timeout(timeout):
                while True:
                    ch = await reader.read(1)
                    if not ch:
                        return b""
                    stripped = _strip_iac(ch)
                    if stripped:
                        return stripped
        except TimeoutError:
            return b""

    async def send_paged(text: str) -> None:
        """Send *text* 20 lines at a time, pausing with --More-- between pages.

        Each line is sent with CRLF endings (real IOS uses \\r\\n).
        """
        lines = text.splitlines()
        # Re-join with \r\n so the client sees proper Telnet line endings.
        crlf_lines = [line + "\r\n" for line in lines]
        i = 0
        while i < len(crlf_lines):
            chunk = crlf_lines[i : i + _PAGE_SIZE]
            await send("".join(chunk).encode())
            i += _PAGE_SIZE
            if i < len(crlf_lines):
                await send(b"\r\n --More-- ")
                await recv_byte()

    try:
        # --- WAIT_USERNAME ---
        await send(b"\r\nUsername: ")
        username = await recv_line()

        # --- WAIT_PASSWORD ---
        await send(b"Password: ")
        password = await recv_line()

        if username != "igor" or password != "igor":
            await send(b"\r\n% Login invalid\r\n")
            writer.close()
            return

        # --- OP_MODE LOOP ---
        while True:
            await send(_PROMPT)
            command = await recv_line()
            cmd_stripped = command.strip()
            cmd_lower = cmd_stripped.lower()

            if cmd_lower in ("exit", "quit", "logout"):
                writer.close()
                return

            if not cmd_lower.startswith("show"):
                await send(b"\r\n% This system is read-only. Use show commands only.\r\n")
                continue

            # Look up the command (case-insensitive, Fa expansion, dynamic clock)
            response = _lookup_show_command(cmd_stripped)
            if response is None:
                # IOS-style caret error: mark the first unknown token
                # Find where the unknown part starts (after "show ")
                tokens = cmd_stripped.split()
                # Caret sits under the second word (the first unknown keyword)
                prefix = "show "
                caret_pos = len(prefix) if len(tokens) > 1 else len(cmd_stripped)
                caret_line = " " * caret_pos + "^"
                await send(
                    f"\r\n{cmd_stripped}\r\n{caret_line}\r\n"
                    f"% Invalid input detected at '^' marker.\r\n".encode()
                )
                continue

            await send_paged(response)

    except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# SNMP agent (raw UDP DatagramProtocol)
# ---------------------------------------------------------------------------
#
# We use pysnmp's low-level codec (pysnmp.proto.api.v2c) to decode incoming
# PDUs and build responses.  This avoids the full dispatcher/MIB-compiler
# stack while still being correct SNMPv2c on the wire.

# OID table: dotted-string OID → (type_name, value)
# type names map to pysnmp type constructors below.

_COMMUNITY = b"public"

# Build ifDescr, ifAdminStatus, ifOperStatus, ifInErrors for 24 interfaces
def _build_oid_table() -> dict[str, tuple[str, Any]]:
    t: dict[str, tuple[str, Any]] = {}

    # system group
    t["1.3.6.1.2.1.1.1.0"] = ("OctetString", b"Cisco IOS Software, C2950 (WS-C2950-24), Version 12.1(22)EA14 - OLDSW-2950")
    t["1.3.6.1.2.1.1.2.0"] = ("ObjectIdentifier", (1, 3, 6, 1, 4, 1, 9, 1, 324))
    t["1.3.6.1.2.1.1.3.0"] = ("TimeTicks", 1234567890)
    t["1.3.6.1.2.1.1.4.0"] = ("OctetString", b"admin@example.com")
    t["1.3.6.1.2.1.1.5.0"] = ("OctetString", b"OLDSW-2950")
    t["1.3.6.1.2.1.1.6.0"] = ("OctetString", b"Server Room")
    t["1.3.6.1.2.1.1.7.0"] = ("Integer", 72)  # ifIndex count

    # interfaces.ifNumber.0
    t["1.3.6.1.2.1.2.1.0"] = ("Integer", 24)

    for idx in range(1, 25):
        # ifDescr  (1.3.6.1.2.1.2.2.1.2.<idx>)
        t[f"1.3.6.1.2.1.2.2.1.1.{idx}"] = ("Integer", idx)   # ifIndex
        t[f"1.3.6.1.2.1.2.2.1.2.{idx}"] = ("OctetString", f"Fa0/{idx}".encode())
        t[f"1.3.6.1.2.1.2.2.1.3.{idx}"] = ("Integer", 6)     # ifType: ethernetCsmacd
        t[f"1.3.6.1.2.1.2.2.1.4.{idx}"] = ("Integer", 1500)  # ifMtu
        t[f"1.3.6.1.2.1.2.2.1.5.{idx}"] = ("Gauge32", 100000000)  # ifSpeed
        t[f"1.3.6.1.2.1.2.2.1.6.{idx}"] = ("OctetString", bytes([0x00, 0x1A, 0x2B, 0x3C, 0x4D, idx]))
        # ifAdminStatus: 1 (up) for all
        t[f"1.3.6.1.2.1.2.2.1.7.{idx}"] = ("Integer", 1)
        # ifOperStatus: 2 (down) for Fa0/12, 1 (up) for others
        t[f"1.3.6.1.2.1.2.2.1.8.{idx}"] = ("Integer", 2 if idx == 12 else 1)
        # ifLastChange
        t[f"1.3.6.1.2.1.2.2.1.9.{idx}"] = ("TimeTicks", 86400 * idx)
        # ifInOctets, ifInUcastPkts, ifInNUcastPkts, ifInDiscards
        t[f"1.3.6.1.2.1.2.2.1.10.{idx}"] = ("Counter32", idx * 1000000)
        t[f"1.3.6.1.2.1.2.2.1.11.{idx}"] = ("Counter32", idx * 10000)
        t[f"1.3.6.1.2.1.2.2.1.12.{idx}"] = ("Counter32", 0)
        t[f"1.3.6.1.2.1.2.2.1.13.{idx}"] = ("Counter32", 0)
        # ifInErrors: non-zero for Fa0/12, zero for others
        t[f"1.3.6.1.2.1.2.2.1.14.{idx}"] = ("Counter32", 42 if idx == 12 else 0)
        # ifInUnknownProtos, ifOutOctets, ifOutUcastPkts, ifOutNUcastPkts,
        # ifOutDiscards, ifOutErrors, ifOutQLen, ifSpecific
        t[f"1.3.6.1.2.1.2.2.1.15.{idx}"] = ("Counter32", 0)
        t[f"1.3.6.1.2.1.2.2.1.16.{idx}"] = ("Counter32", idx * 500000)
        t[f"1.3.6.1.2.1.2.2.1.17.{idx}"] = ("Counter32", idx * 5000)
        t[f"1.3.6.1.2.1.2.2.1.18.{idx}"] = ("Counter32", 0)
        t[f"1.3.6.1.2.1.2.2.1.19.{idx}"] = ("Counter32", 0)
        t[f"1.3.6.1.2.1.2.2.1.20.{idx}"] = ("Counter32", 0)
        t[f"1.3.6.1.2.1.2.2.1.21.{idx}"] = ("Gauge32", 0)
        t[f"1.3.6.1.2.1.2.2.1.22.{idx}"] = ("ObjectIdentifier", (0, 0))

    return t


_OID_TABLE: dict[str, tuple[str, Any]] = _build_oid_table()
# Sorted list of OIDs for GETNEXT traversal
_OID_SORTED: list[str] = sorted(
    _OID_TABLE.keys(),
    key=lambda x: tuple(int(p) for p in x.split(".")),
)


def _oid_to_tuple(oid_str: str) -> tuple[int, ...]:
    return tuple(int(p) for p in oid_str.split("."))


def _tuple_to_oid(t: tuple[int, ...]) -> str:
    return ".".join(str(x) for x in t)


def _next_oid(oid_str: str) -> str | None:
    """Return the lexicographically next OID in the table, or None."""
    request_tuple = _oid_to_tuple(oid_str)
    for candidate in _OID_SORTED:
        if _oid_to_tuple(candidate) > request_tuple:
            return candidate
    return None


# ---------------------------------------------------------------------------
# Minimal BER encoder/decoder for SNMPv2c
# ---------------------------------------------------------------------------
#
# We use pysnmp's existing codec where possible.  The encode/decode functions
# below handle the PDU layer without requiring the MIB compiler.

def _encode_length(length: int) -> bytes:
    if length < 128:
        return bytes([length])
    elif length < 256:
        return bytes([0x81, length])
    else:
        return bytes([0x82, (length >> 8) & 0xFF, length & 0xFF])


def _encode_tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _encode_length(len(value)) + value


def _decode_length(data: bytes, offset: int) -> tuple[int, int]:
    """Return (length, new_offset)."""
    if data[offset] < 128:
        return data[offset], offset + 1
    n = data[offset] & 0x7F
    length = 0
    for i in range(n):
        length = (length << 8) | data[offset + 1 + i]
    return length, offset + 1 + n


def _decode_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    """Return (tag, value_bytes, new_offset)."""
    tag = data[offset]
    length, offset = _decode_length(data, offset + 1)
    value = data[offset : offset + length]
    return tag, value, offset + length


def _encode_oid(oid_tuple: tuple[int, ...]) -> bytes:
    if len(oid_tuple) < 2:
        raise ValueError("OID must have at least 2 components")
    first = oid_tuple[0] * 40 + oid_tuple[1]
    result = bytearray()
    for component in (first,) + oid_tuple[2:]:
        if component == 0:
            result.append(0)
        else:
            parts = []
            while component:
                parts.append(component & 0x7F)
                component >>= 7
            parts.reverse()
            for i, p in enumerate(parts):
                result.append(p | (0x80 if i < len(parts) - 1 else 0))
    return bytes(result)


def _decode_oid(data: bytes) -> tuple[int, ...]:
    if not data:
        return ()
    first = data[0]
    result = [first // 40, first % 40]
    i = 1
    while i < len(data):
        val = 0
        while i < len(data):
            b = data[i]
            i += 1
            val = (val << 7) | (b & 0x7F)
            if not (b & 0x80):
                break
        result.append(val)
    return tuple(result)


def _encode_integer(value: int) -> bytes:
    if value == 0:
        return b"\x00"
    result = []
    negative = value < 0
    while value not in (0, -1):
        result.append(value & 0xFF)
        value >>= 8
    # Ensure sign bit is correct
    if negative and not (result[-1] & 0x80):
        result.append(0xFF)
    elif not negative and (result[-1] & 0x80):
        result.append(0x00)
    result.reverse()
    return bytes(result)


def _encode_varbind(oid_str: str, type_name: str, value: Any) -> bytes:
    """Encode a single VarBind as BER."""
    oid_tuple = _oid_to_tuple(oid_str)
    oid_bytes = _encode_tlv(0x06, _encode_oid(oid_tuple))

    if type_name == "OctetString":
        v_bytes = _encode_tlv(0x04, value if isinstance(value, bytes) else str(value).encode())
    elif type_name == "Integer":
        v_bytes = _encode_tlv(0x02, _encode_integer(int(value)))
    elif type_name == "TimeTicks":
        raw = struct.pack(">I", int(value) & 0xFFFFFFFF)
        # strip leading zeros but keep at least one byte
        raw = raw.lstrip(b"\x00") or b"\x00"
        v_bytes = _encode_tlv(0x43, raw)
    elif type_name == "Counter32":
        raw = struct.pack(">I", int(value) & 0xFFFFFFFF)
        raw = raw.lstrip(b"\x00") or b"\x00"
        v_bytes = _encode_tlv(0x41, raw)
    elif type_name == "Gauge32":
        raw = struct.pack(">I", int(value) & 0xFFFFFFFF)
        raw = raw.lstrip(b"\x00") or b"\x00"
        v_bytes = _encode_tlv(0x42, raw)
    elif type_name == "ObjectIdentifier":
        v_bytes = _encode_tlv(0x06, _encode_oid(tuple(value)))
    else:
        v_bytes = _encode_tlv(0x05, b"")  # Null fallback

    return _encode_tlv(0x30, oid_bytes + v_bytes)


def _encode_no_such_object(oid_str: str) -> bytes:
    """Encode VarBind with noSuchObject exception."""
    oid_tuple = _oid_to_tuple(oid_str)
    oid_bytes = _encode_tlv(0x06, _encode_oid(oid_tuple))
    no_such = _encode_tlv(0x80, b"")  # noSuchObject tag
    return _encode_tlv(0x30, oid_bytes + no_such)


def _encode_end_of_mib_view(oid_str: str) -> bytes:
    oid_tuple = _oid_to_tuple(oid_str)
    oid_bytes = _encode_tlv(0x06, _encode_oid(oid_tuple))
    eom = _encode_tlv(0x82, b"")  # endOfMibView
    return _encode_tlv(0x30, oid_bytes + eom)


class _SnmpProtocol(asyncio.DatagramProtocol):
    """Minimal SNMPv2c agent DatagramProtocol."""

    def __init__(self) -> None:
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:  # type: ignore[override]
        self._transport = transport

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        try:
            response = self._process(data)
        except Exception:
            return
        if response and self._transport:
            self._transport.sendto(response, addr)

    def _process(self, data: bytes) -> bytes | None:
        # Outer SEQUENCE
        if data[0] != 0x30:
            return None
        _, seq_value, _ = _decode_tlv(data, 0)
        offset = 0

        # version INTEGER
        tag, ver_bytes, offset = _decode_tlv(seq_value, offset)
        if tag != 0x02:
            return None
        version = int.from_bytes(ver_bytes, "big")
        if version != 1:  # SNMPv2c = version 1 on the wire
            return None

        # community OCTET STRING
        tag, community_bytes, offset = _decode_tlv(seq_value, offset)
        if tag != 0x04:
            return None
        if community_bytes != _COMMUNITY:
            return None  # silently discard wrong community

        # PDU
        pdu_tag, pdu_bytes, _ = _decode_tlv(seq_value, offset)

        # PDU tags: 0xA0=GetRequest, 0xA1=GetNextRequest, 0xA3=SetRequest, 0xA2=GetResponse
        if pdu_tag == 0xA3:
            # SET → notWritable error
            return self._build_error_response(
                pdu_bytes, community_bytes, error_status=17, error_index=1
            )
        elif pdu_tag in (0xA0, 0xA1):
            is_getnext = pdu_tag == 0xA1
            return self._build_get_response(pdu_bytes, community_bytes, is_getnext)
        return None

    def _decode_varbind_oids(self, varlist_bytes: bytes) -> list[str]:
        oids = []
        offset = 0
        while offset < len(varlist_bytes):
            # Each VarBind is a SEQUENCE
            tag, vb_bytes, offset = _decode_tlv(varlist_bytes, offset)
            if tag != 0x30:
                break
            # First item: OID
            oid_tag, oid_bytes, _ = _decode_tlv(vb_bytes, 0)
            if oid_tag == 0x06:
                oid_tuple = _decode_oid(oid_bytes)
                oids.append(_tuple_to_oid(oid_tuple))
        return oids

    def _build_get_response(
        self, pdu_bytes: bytes, community: bytes, is_getnext: bool
    ) -> bytes:
        pdu_offset = 0
        # request-id
        tag, req_id_bytes, pdu_offset = _decode_tlv(pdu_bytes, pdu_offset)
        # error-status
        tag, _, pdu_offset = _decode_tlv(pdu_bytes, pdu_offset)
        # error-index
        tag, _, pdu_offset = _decode_tlv(pdu_bytes, pdu_offset)
        # VarBindList
        tag, varlist_bytes, _ = _decode_tlv(pdu_bytes, pdu_offset)

        oids = self._decode_varbind_oids(varlist_bytes)
        response_varbinds = b""

        for oid in oids:
            if is_getnext:
                next_oid = _next_oid(oid)
                if next_oid is None:
                    response_varbinds += _encode_end_of_mib_view(oid)
                    continue
                lookup_oid = next_oid
            else:
                lookup_oid = oid

            entry = _OID_TABLE.get(lookup_oid)
            if entry is None:
                response_varbinds += _encode_no_such_object(lookup_oid)
            else:
                response_varbinds += _encode_varbind(lookup_oid, entry[0], entry[1])

        varlist = _encode_tlv(0x30, response_varbinds)
        req_id_tlv = _encode_tlv(0x02, req_id_bytes)
        error_status = _encode_tlv(0x02, b"\x00")
        error_index = _encode_tlv(0x02, b"\x00")
        pdu = _encode_tlv(0xA2, req_id_tlv + error_status + error_index + varlist)

        community_tlv = _encode_tlv(0x04, community)
        version_tlv = _encode_tlv(0x02, b"\x01")
        return _encode_tlv(0x30, version_tlv + community_tlv + pdu)

    def _build_error_response(
        self, pdu_bytes: bytes, community: bytes, error_status: int, error_index: int
    ) -> bytes:
        pdu_offset = 0
        tag, req_id_bytes, pdu_offset = _decode_tlv(pdu_bytes, pdu_offset)
        tag, _, pdu_offset = _decode_tlv(pdu_bytes, pdu_offset)
        tag, _, pdu_offset = _decode_tlv(pdu_bytes, pdu_offset)
        tag, varlist_bytes, _ = _decode_tlv(pdu_bytes, pdu_offset)

        # Echo back varbinds unchanged
        oids = self._decode_varbind_oids(varlist_bytes)
        response_varbinds = b""
        for oid in oids:
            oid_tuple = _oid_to_tuple(oid)
            oid_bytes = _encode_tlv(0x06, _encode_oid(oid_tuple))
            null_v = _encode_tlv(0x05, b"")
            response_varbinds += _encode_tlv(0x30, oid_bytes + null_v)

        varlist = _encode_tlv(0x30, response_varbinds)
        req_id_tlv = _encode_tlv(0x02, req_id_bytes)
        err_st = _encode_tlv(0x02, _encode_integer(error_status))
        err_idx = _encode_tlv(0x02, _encode_integer(error_index))
        pdu = _encode_tlv(0xA2, req_id_tlv + err_st + err_idx + varlist)

        community_tlv = _encode_tlv(0x04, community)
        version_tlv = _encode_tlv(0x02, b"\x01")
        return _encode_tlv(0x30, version_tlv + community_tlv + pdu)


# ---------------------------------------------------------------------------
# FakeSwitchServer — wraps both servers in an asyncio event loop
# ---------------------------------------------------------------------------

class FakeSwitchServer:
    """Runs Telnet and SNMP fake servers in a background asyncio event loop."""

    def __init__(self, telnet_port: int = 2323, snmp_port: int = 1161) -> None:
        self.telnet_port = telnet_port
        self.snmp_port = snmp_port
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None

    def run(self) -> None:
        """Start the event loop (call from a background thread)."""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._serve())
        self._loop.close()

    def stop(self) -> None:
        """Signal the event loop to stop."""
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)

    async def _serve(self) -> None:
        self._stop_event = asyncio.Event()

        # Telnet server
        telnet_server = await asyncio.start_server(
            _handle_telnet_client,
            "127.0.0.1",
            self.telnet_port,
        )

        # SNMP UDP server
        loop = asyncio.get_running_loop()
        snmp_transport, _ = await loop.create_datagram_endpoint(
            _SnmpProtocol,
            local_addr=("127.0.0.1", self.snmp_port),
        )

        try:
            await self._stop_event.wait()
        finally:
            telnet_server.close()
            await telnet_server.wait_closed()
            snmp_transport.close()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Fake 2950-style switch for demos and tests")
    parser.add_argument("--telnet-port", type=int, default=2323)
    parser.add_argument("--snmp-port", type=int, default=1161)
    args = parser.parse_args()

    server = FakeSwitchServer(telnet_port=args.telnet_port, snmp_port=args.snmp_port)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    stop_event = asyncio.Event()

    def _shutdown(sig: int) -> None:
        loop.call_soon_threadsafe(stop_event.set)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _shutdown, sig)
        except (NotImplementedError, ValueError):
            pass

    async def _run() -> None:
        await asyncio.start_server(
            _handle_telnet_client, "127.0.0.1", args.telnet_port
        )
        await loop.create_datagram_endpoint(
            _SnmpProtocol, local_addr=("127.0.0.1", args.snmp_port)
        )
        await stop_event.wait()

    try:
        loop.run_until_complete(_run())
    except KeyboardInterrupt:
        pass
    finally:
        loop.close()


if __name__ == "__main__":
    main()
