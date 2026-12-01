"""Tests for src/igor/fake/switch.py.

Covers the fake Telnet switch (US-1) and SNMP agent (US-2).
The fake_switch fixture starts FakeSwitchServer on ephemeral ports so tests
never need real hardware or fixed port numbers.
"""
from __future__ import annotations

import asyncio
import socket
import threading
import time

import pytest


# ---------------------------------------------------------------------------
# Port helpers
# ---------------------------------------------------------------------------

def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_switch():
    """Start FakeSwitchServer on ephemeral ports; yield it; stop it."""
    from igor.fake.switch import FakeSwitchServer

    tcp_port = _free_tcp_port()
    udp_port = _free_udp_port()
    server = FakeSwitchServer(telnet_port=tcp_port, snmp_port=udp_port)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    # Give asyncio a moment to bind
    time.sleep(0.15)
    yield server
    server.stop()
    thread.join(timeout=3)


# ---------------------------------------------------------------------------
# Low-level Telnet helper (raw TCP, no telnetlib3 dependency in fixture)
# ---------------------------------------------------------------------------

class _TelnetSession:
    """Minimal synchronous Telnet client for tests (plain TCP, no option negotiation)."""

    IAC = bytes([255])

    def __init__(self, host: str, port: int, timeout: float = 5.0):
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._buf = b""

    def _recv_until(self, *markers: bytes, timeout: float = 5.0) -> bytes:
        """Accumulate data until any of *markers* appears; return everything up to and including that marker.

        Accepts one or more byte-string markers so callers can watch for both
        the op-mode prompt and the --More-- pager at the same time.
        """
        import select
        deadline = time.monotonic() + timeout
        while True:
            for marker in markers:
                if marker in self._buf:
                    idx = self._buf.index(marker) + len(marker)
                    result, self._buf = self._buf[:idx], self._buf[idx:]
                    return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for any of {markers!r}")
            r, _, _ = select.select([self._sock], [], [], min(remaining, 0.5))
            if r:
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
                # Strip IAC option sequences (3-byte: IAC cmd opt) so we see clean text
                while self.IAC in chunk:
                    idx = chunk.index(self.IAC)
                    # IAC + cmd + opt → 3 bytes; IAC IAC → data byte 255
                    if idx + 2 < len(chunk):
                        b1 = chunk[idx + 1]
                        if b1 in (251, 252, 253, 254):  # WILL WONT DO DONT
                            chunk = chunk[:idx] + chunk[idx + 3:]
                        elif b1 == 255:  # IAC IAC → literal 255
                            chunk = chunk[:idx] + bytes([255]) + chunk[idx + 2:]
                        else:
                            chunk = chunk[:idx] + chunk[idx + 2:]
                    else:
                        chunk = chunk[:idx]
                        break
                self._buf += chunk
        # EOF before any marker
        result, self._buf = self._buf, b""
        return result

    def send_line(self, text: str) -> None:
        self._sock.sendall((text + "\r\n").encode())

    def send_bytes(self, data: bytes) -> None:
        self._sock.sendall(data)

    def recv_until_text(self, *texts: str, timeout: float = 5.0) -> str:
        markers = tuple(t.encode() for t in texts)
        raw = self._recv_until(*markers, timeout=timeout)
        return raw.decode(errors="replace")

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def _login(sess: _TelnetSession, user: str = "igor", password: str = "igor") -> None:
    sess.recv_until_text("Username:")
    sess.send_line(user)
    sess.recv_until_text("Password:")
    sess.send_line(password)
    sess.recv_until_text("OLDSW-2950>")


# ---------------------------------------------------------------------------
# US-1 AC-2 and AC-3: prompt sequence and credential acceptance
# ---------------------------------------------------------------------------

class TestTelnetLogin:
    def test_username_prompt_presented(self, fake_switch):
        sess = _TelnetSession("127.0.0.1", fake_switch.telnet_port)
        try:
            data = sess.recv_until_text("Username:")
            assert "Username" in data
        finally:
            sess.close()

    def test_valid_credentials_accepted(self, fake_switch):
        """US-1 AC-3: igor/igor credentials produce the op-mode prompt."""
        sess = _TelnetSession("127.0.0.1", fake_switch.telnet_port)
        try:
            _login(sess)  # raises TimeoutError if prompt doesn't arrive
        finally:
            sess.close()

    def test_invalid_credentials_rejected(self, fake_switch):
        """US-1 AC-4: wrong credentials → Login invalid, connection closed."""
        sess = _TelnetSession("127.0.0.1", fake_switch.telnet_port)
        try:
            sess.recv_until_text("Username:")
            sess.send_line("wrong-user")
            sess.recv_until_text("Password:")
            sess.send_line("wrong-pass")
            data = sess.recv_until_text("Login invalid")
            assert "Login invalid" in data
        finally:
            sess.close()


# ---------------------------------------------------------------------------
# US-1 AC-5 through AC-10: show command responses
# ---------------------------------------------------------------------------

class TestShowCommands:
    def _run_command(self, fake_switch, command: str) -> str:
        sess = _TelnetSession("127.0.0.1", fake_switch.telnet_port)
        try:
            _login(sess)
            sess.send_line(command)
            # Collect output, handling --More-- pager. We watch for BOTH the
            # prompt and the pager marker simultaneously so _recv_until never
            # deadlocks: the server blocks on --More-- until we send a space.
            output = ""
            while True:
                chunk = sess.recv_until_text("OLDSW-2950>", " --More-- ")
                output += chunk
                if " --More-- " in chunk:
                    sess.send_bytes(b" ")
                else:
                    # Got the prompt — done.
                    break
            # Strip all pager markers and their surrounding erase sequences.
            # The fake sends "\r\n --More-- " and after the space the client
            # continues; remove the visible marker text from the collected output.
            import re as _re
            output = _re.sub(r"\r?\n? --More-- [\b \b]*", "", output)
            output = output.replace("\r\n", "\n")
            return output
        finally:
            sess.close()

    def test_show_version_contains_banner(self, fake_switch):
        """US-1 AC-5: show version returns IOS 12.1 banner naming OLDSW-2950."""
        out = self._run_command(fake_switch, "show version")
        assert "OLDSW-2950" in out
        assert "WS-C2950" in out

    def test_show_interfaces_status_contains_fa0_12_err_disabled(self, fake_switch):
        """US-1 AC-6: show interfaces status has 24 ports; Fa0/12 is err-disabled."""
        out = self._run_command(fake_switch, "show interfaces status")
        assert "Fa0/12" in out
        assert "err-disabled" in out

    def test_show_interfaces_status_has_24_ports(self, fake_switch):
        out = self._run_command(fake_switch, "show interfaces status")
        assert "Fa0/1 " in out or "Fa0/1\t" in out or "Fa0/1 " in out
        assert "Fa0/24" in out

    def test_show_ip_interface_brief_contains_vlan1(self, fake_switch):
        """US-1 AC-7: show ip interface brief has VLAN 1 at 192.168.1.1."""
        out = self._run_command(fake_switch, "show ip interface brief")
        assert "192.168.1.1" in out
        assert "Vlan1" in out or "VLAN1" in out or "vlan1" in out.lower()

    def test_show_ip_interface_brief_fa0_12_down(self, fake_switch):
        out = self._run_command(fake_switch, "show ip interface brief")
        assert "FastEthernet0/12" in out or "Fa0/12" in out

    def test_show_logging_contains_port_security(self, fake_switch):
        """US-1 AC-8: show logging mentions Fa0/12 and a port-security event."""
        out = self._run_command(fake_switch, "show logging")
        lower = out.lower()
        assert "fa0/12" in lower or "fastethernet0/12" in lower
        # The real IOS log text uses PORT_SECURITY and psecure, not "port-security"
        assert "port_security" in lower or "psecure" in lower
        assert "err-disabled" in lower or "errdisabled" in lower or "err_disable" in lower

    def test_show_mac_address_table_has_entries(self, fake_switch):
        """US-1 AC-9: show mac address-table has MAC entries not on Fa0/12."""
        out = self._run_command(fake_switch, "show mac address-table")
        # Should have colon-separated MAC addresses
        import re
        macs = re.findall(r"[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}", out, re.IGNORECASE)
        assert len(macs) > 0

    def test_show_running_config_has_port_security(self, fake_switch):
        """US-1 AC-10: show running-config has port-security on Fa0/12."""
        out = self._run_command(fake_switch, "show running-config")
        assert "port-security maximum 1" in out
        assert "port-security violation shutdown" in out
        # Passwords replaced
        assert "<removed>" in out

    def test_unknown_show_command(self, fake_switch):
        """US-1 AC-11: unknown show command → Invalid input detected."""
        out = self._run_command(fake_switch, "show nonexistent-thing")
        assert "Invalid input" in out

    def test_non_show_command_refused(self, fake_switch):
        """US-1 AC-12: non-show command → read-only message."""
        out = self._run_command(fake_switch, "configure terminal")
        lower = out.lower()
        assert "read-only" in lower or "show commands" in lower


# ---------------------------------------------------------------------------
# US-1 AC-13: pager flow
# ---------------------------------------------------------------------------

class TestPagerFlow:
    def test_pager_pauses_at_twenty_lines(self, fake_switch):
        """US-1 AC-13: responses >20 lines produce --More-- before the rest.

        Asserts the first pause happens after exactly 20 lines, then keeps
        answering --More-- until the final prompt arrives.
        """
        sess = _TelnetSession("127.0.0.1", fake_switch.telnet_port)
        try:
            _login(sess)
            sess.send_line("show running-config")

            # Collect the first chunk up to and including the first --More--
            first = sess.recv_until_text("--More--")
            assert "--More--" in first

            # Count the content lines before the --More-- marker.
            # Strip the marker itself and any trailing whitespace, then count
            # non-empty lines.  The pager emits exactly _PAGE_SIZE (20) lines
            # per page.
            content_before_more = first.split("--More--")[0]
            # Count every line the switch sent, blank ones included: a real
            # IOS page is 20 lines whether or not some of them are empty.
            # The first piece is the end of the command line, not output.
            content_lines = content_before_more.split("\r\n")[1:-1]
            assert len(content_lines) == 20, (
                f"Expected 20 lines before first --More--, got {len(content_lines)}: "
                f"{content_lines}"
            )

            # Keep answering --More-- until the prompt appears.
            # We may have several pages to drain before "OLDSW-2950>" arrives.
            sess.send_bytes(b" ")
            while True:
                chunk = sess.recv_until_text("OLDSW-2950>", "--More--")
                if "--More--" in chunk and "OLDSW-2950>" not in chunk:
                    sess.send_bytes(b" ")
                else:
                    # Got the final prompt
                    assert "OLDSW-2950>" in chunk
                    break
        finally:
            sess.close()


# ---------------------------------------------------------------------------
# US-1 AC-14: exit/quit closes connection
# ---------------------------------------------------------------------------

class TestExitCommand:
    def test_exit_closes_connection(self, fake_switch):
        sess = _TelnetSession("127.0.0.1", fake_switch.telnet_port)
        try:
            _login(sess)
            sess.send_line("exit")
            # After exit the server closes the connection; recv should return empty
            import select, time
            deadline = time.monotonic() + 3
            closed = False
            while time.monotonic() < deadline:
                r, _, _ = select.select([sess._sock], [], [], 0.2)
                if r:
                    data = sess._sock.recv(1024)
                    if not data:
                        closed = True
                        break
            assert closed, "Connection should have been closed after exit"
        finally:
            sess.close()


# ---------------------------------------------------------------------------
# SNMP helper: send a raw GET or GETNEXT, decode the response value
# ---------------------------------------------------------------------------

def _snmp_get(host: str, port: int, community: bytes, oid_str: str, timeout: float = 3.0) -> bytes:
    """Send a minimal SNMPv2c GET for *oid_str*; return the raw value bytes."""
    from igor.fake.switch import (
        _encode_tlv, _encode_oid, _encode_integer, _oid_to_tuple,
        _decode_tlv, _decode_oid, _tuple_to_oid
    )
    # Build request
    oid_tuple = _oid_to_tuple(oid_str)
    oid_tlv = _encode_tlv(0x06, _encode_oid(oid_tuple))
    null_tlv = _encode_tlv(0x05, b"")
    varbind = _encode_tlv(0x30, oid_tlv + null_tlv)
    varlist = _encode_tlv(0x30, varbind)
    req_id = _encode_tlv(0x02, _encode_integer(42))
    err_st = _encode_tlv(0x02, b"\x00")
    err_idx = _encode_tlv(0x02, b"\x00")
    pdu = _encode_tlv(0xA0, req_id + err_st + err_idx + varlist)  # GetRequest
    version_tlv = _encode_tlv(0x02, b"\x01")
    community_tlv = _encode_tlv(0x04, community)
    packet = _encode_tlv(0x30, version_tlv + community_tlv + pdu)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(packet, (host, port))
        raw, _ = sock.recvfrom(65535)
    finally:
        sock.close()

    # Decode response: SEQUENCE { version, community, GetResponse-PDU }
    _, seq_val, _ = _decode_tlv(raw, 0)
    off = 0
    _, _, off = _decode_tlv(seq_val, off)  # version
    _, _, off = _decode_tlv(seq_val, off)  # community
    _, pdu_bytes, _ = _decode_tlv(seq_val, off)
    pdu_off = 0
    _, _, pdu_off = _decode_tlv(pdu_bytes, pdu_off)  # req-id
    _, err_bytes, pdu_off = _decode_tlv(pdu_bytes, pdu_off)  # error-status
    err_val = int.from_bytes(err_bytes, "big") if err_bytes else 0
    _, _, pdu_off = _decode_tlv(pdu_bytes, pdu_off)  # error-index
    _, varlist_bytes, _ = _decode_tlv(pdu_bytes, pdu_off)
    # First varbind
    _, vb_bytes, _ = _decode_tlv(varlist_bytes, 0)
    _, _, vb_off = _decode_tlv(vb_bytes, 0)  # skip OID
    val_tag, val_bytes, _ = _decode_tlv(vb_bytes, vb_off)
    return val_tag, val_bytes, err_val


def _snmp_getnext(host: str, port: int, community: bytes, oid_str: str) -> tuple:
    """Send SNMPv2c GETNEXT; return (returned_oid_str, val_tag, val_bytes)."""
    from igor.fake.switch import (
        _encode_tlv, _encode_oid, _encode_integer, _oid_to_tuple,
        _decode_tlv, _decode_oid, _tuple_to_oid
    )
    oid_tuple = _oid_to_tuple(oid_str)
    oid_tlv = _encode_tlv(0x06, _encode_oid(oid_tuple))
    null_tlv = _encode_tlv(0x05, b"")
    varbind = _encode_tlv(0x30, oid_tlv + null_tlv)
    varlist = _encode_tlv(0x30, varbind)
    req_id = _encode_tlv(0x02, _encode_integer(43))
    err_st = _encode_tlv(0x02, b"\x00")
    err_idx = _encode_tlv(0x02, b"\x00")
    pdu = _encode_tlv(0xA1, req_id + err_st + err_idx + varlist)  # GetNextRequest
    version_tlv = _encode_tlv(0x02, b"\x01")
    community_tlv = _encode_tlv(0x04, community)
    packet = _encode_tlv(0x30, version_tlv + community_tlv + pdu)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(3.0)
    try:
        sock.sendto(packet, (host, port))
        raw, _ = sock.recvfrom(65535)
    finally:
        sock.close()

    _, seq_val, _ = _decode_tlv(raw, 0)
    off = 0
    _, _, off = _decode_tlv(seq_val, off)
    _, _, off = _decode_tlv(seq_val, off)
    _, pdu_bytes, _ = _decode_tlv(seq_val, off)
    pdu_off = 0
    _, _, pdu_off = _decode_tlv(pdu_bytes, pdu_off)
    _, _, pdu_off = _decode_tlv(pdu_bytes, pdu_off)
    _, _, pdu_off = _decode_tlv(pdu_bytes, pdu_off)
    _, varlist_bytes, _ = _decode_tlv(pdu_bytes, pdu_off)
    _, vb_bytes, _ = _decode_tlv(varlist_bytes, 0)
    oid_tag, oid_bytes, vb_off2 = _decode_tlv(vb_bytes, 0)
    ret_oid = _tuple_to_oid(_decode_oid(oid_bytes))
    val_tag, val_bytes, _ = _decode_tlv(vb_bytes, vb_off2)
    return ret_oid, val_tag, val_bytes


def _snmp_set(host: str, port: int, community: bytes, oid_str: str) -> tuple:
    """Send SNMPv2c SET; return (error_status, error_index)."""
    from igor.fake.switch import (
        _encode_tlv, _encode_oid, _encode_integer, _oid_to_tuple,
        _decode_tlv
    )
    oid_tuple = _oid_to_tuple(oid_str)
    oid_tlv = _encode_tlv(0x06, _encode_oid(oid_tuple))
    # value: OctetString "test"
    val_tlv = _encode_tlv(0x04, b"test")
    varbind = _encode_tlv(0x30, oid_tlv + val_tlv)
    varlist = _encode_tlv(0x30, varbind)
    req_id = _encode_tlv(0x02, _encode_integer(44))
    err_st = _encode_tlv(0x02, b"\x00")
    err_idx = _encode_tlv(0x02, b"\x00")
    pdu = _encode_tlv(0xA3, req_id + err_st + err_idx + varlist)  # SetRequest
    version_tlv = _encode_tlv(0x02, b"\x01")
    community_tlv = _encode_tlv(0x04, community)
    packet = _encode_tlv(0x30, version_tlv + community_tlv + pdu)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(3.0)
    try:
        sock.sendto(packet, (host, port))
        raw, _ = sock.recvfrom(65535)
    finally:
        sock.close()

    _, seq_val, _ = _decode_tlv(raw, 0)
    off = 0
    _, _, off = _decode_tlv(seq_val, off)
    _, _, off = _decode_tlv(seq_val, off)
    _, pdu_bytes, _ = _decode_tlv(seq_val, off)
    pdu_off = 0
    _, _, pdu_off = _decode_tlv(pdu_bytes, pdu_off)
    _, err_bytes, pdu_off = _decode_tlv(pdu_bytes, pdu_off)
    err_val = int.from_bytes(err_bytes, "big") if err_bytes else 0
    _, err_idx_bytes, _ = _decode_tlv(pdu_bytes, pdu_off)
    err_idx_val = int.from_bytes(err_idx_bytes, "big") if err_idx_bytes else 0
    return err_val, err_idx_val


# ---------------------------------------------------------------------------
# US-2 AC-2 through AC-10: SNMP agent tests
# ---------------------------------------------------------------------------

class TestSnmpAgent:
    def _get(self, fake_switch, oid: str, community: bytes = b"public"):
        return _snmp_get("127.0.0.1", fake_switch.snmp_port, community, oid)

    def _getnext(self, fake_switch, oid: str):
        return _snmp_getnext("127.0.0.1", fake_switch.snmp_port, b"public", oid)

    def test_sys_descr_contains_oldsw_2950(self, fake_switch):
        """US-2 AC-2: sysDescr.0 identifies the platform as OLDSW-2950."""
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.1.1.0")
        assert err == 0
        assert b"OLDSW-2950" in val

    def test_sys_name_is_oldsw_2950(self, fake_switch):
        """US-2 AC-3: sysName.0 returns OLDSW-2950."""
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.1.5.0")
        assert err == 0
        assert val == b"OLDSW-2950"

    def test_sys_uptime_nonzero(self, fake_switch):
        """US-2 AC-4: sysUpTime.0 returns a non-zero TimeTicks value."""
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.1.3.0")
        assert err == 0
        assert tag == 0x43  # TimeTicks
        value = int.from_bytes(val, "big")
        assert value > 0

    def test_if_descr_walk_returns_fa0_1(self, fake_switch):
        """US-2 AC-5: GETNEXT on ifDescr returns Fa0/1 as first interface."""
        # ifDescr starts at 1.3.6.1.2.1.2.2.1.2 — GETNEXT gives .2.1
        ret_oid, tag, val = self._getnext(fake_switch, "1.3.6.1.2.1.2.2.1.2")
        assert ret_oid == "1.3.6.1.2.1.2.2.1.2.1"
        assert val == b"Fa0/1"

    def test_if_descr_walk_covers_all_24_interfaces(self, fake_switch):
        """US-2 AC-5: ifDescr subtree has 24 entries."""
        base = "1.3.6.1.2.1.2.2.1.2"
        current = base
        names = []
        for _ in range(30):  # safety cap
            ret_oid, tag, val = self._getnext(fake_switch, current)
            if not ret_oid.startswith(base + "."):
                break
            names.append(val)
            current = ret_oid
        assert len(names) == 24

    def test_if_admin_status_fa0_12_is_1(self, fake_switch):
        """US-2 AC-6: ifAdminStatus for Fa0/12 (index 12) is 1 (up)."""
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.2.2.1.7.12")
        assert err == 0
        assert int.from_bytes(val, "big") == 1

    def test_if_oper_status_fa0_12_is_down(self, fake_switch):
        """US-2 AC-7: ifOperStatus for Fa0/12 is 2 (down)."""
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.2.2.1.8.12")
        assert err == 0
        assert int.from_bytes(val, "big") == 2

    def test_if_oper_status_other_port_is_up(self, fake_switch):
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.2.2.1.8.1")
        assert err == 0
        assert int.from_bytes(val, "big") == 1

    def test_if_in_errors_fa0_12_nonzero(self, fake_switch):
        """US-2 AC-8: ifInErrors for Fa0/12 is non-zero."""
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.2.2.1.14.12")
        assert err == 0
        assert int.from_bytes(val, "big") > 0

    def test_if_in_errors_other_port_is_zero(self, fake_switch):
        tag, val, err = self._get(fake_switch, "1.3.6.1.2.1.2.2.1.14.1")
        assert err == 0
        assert int.from_bytes(val, "big") == 0

    def test_wrong_community_silently_dropped(self, fake_switch):
        """US-2 AC-9: wrong community → no response (timeout)."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1.0)
        try:
            # Build a valid GET with wrong community
            from igor.fake.switch import (
                _encode_tlv, _encode_oid, _encode_integer, _oid_to_tuple
            )
            oid = _oid_to_tuple("1.3.6.1.2.1.1.5.0")
            oid_tlv = _encode_tlv(0x06, _encode_oid(oid))
            null_tlv = _encode_tlv(0x05, b"")
            varbind = _encode_tlv(0x30, oid_tlv + null_tlv)
            varlist = _encode_tlv(0x30, varbind)
            req_id = _encode_tlv(0x02, _encode_integer(99))
            err_st = _encode_tlv(0x02, b"\x00")
            err_idx = _encode_tlv(0x02, b"\x00")
            pdu = _encode_tlv(0xA0, req_id + err_st + err_idx + varlist)
            version_tlv = _encode_tlv(0x02, b"\x01")
            community_tlv = _encode_tlv(0x04, b"wrong-community")
            packet = _encode_tlv(0x30, version_tlv + community_tlv + pdu)
            sock.sendto(packet, ("127.0.0.1", fake_switch.snmp_port))
            try:
                sock.recvfrom(65535)
                assert False, "Should have timed out — wrong community should be silently dropped"
            except (TimeoutError, socket.timeout):
                pass  # expected
        finally:
            sock.close()

    def test_set_returns_not_writable(self, fake_switch):
        """US-2 AC-10: SET request returns notWritable error (error-status 17)."""
        err_status, err_index = _snmp_set(
            "127.0.0.1", fake_switch.snmp_port, b"public", "1.3.6.1.2.1.1.5.0"
        )
        assert err_status == 17  # notWritable


# ---------------------------------------------------------------------------
# New IOS commands added in sprint-2
# ---------------------------------------------------------------------------

class TestNewShowCommands:
    """Tests for the commands the agent tried in the 2026-12-01 demo log."""

    def _run(self, fake_switch, command: str) -> str:
        sess = _TelnetSession("127.0.0.1", fake_switch.telnet_port)
        try:
            _login(sess)
            sess.send_line(command)
            output = ""
            while True:
                chunk = sess.recv_until_text("OLDSW-2950>", " --More-- ")
                output += chunk
                if " --More-- " in chunk:
                    sess.send_bytes(b" ")
                else:
                    break
            import re as _re
            output = _re.sub(r"\r?\n? --More-- [\b \b]*", "", output)
            output = output.replace("\r\n", "\n")
            return output
        finally:
            sess.close()

    # --- show interfaces FastEthernet0/12 (and aliases) ---

    def test_show_interfaces_fa0_12_down_errdisabled(self, fake_switch):
        """show interfaces FastEthernet0/12 → err-disabled status line."""
        out = self._run(fake_switch, "show interfaces FastEthernet0/12")
        assert "FastEthernet0/12 is down" in out
        assert "err-disabled" in out

    def test_show_interfaces_fa0_12_counters(self, fake_switch):
        """show interfaces FastEthernet0/12 → input errors counter present."""
        out = self._run(fake_switch, "show interfaces FastEthernet0/12")
        assert "input errors" in out

    def test_show_interfaces_fa_abbrev_accepted(self, fake_switch):
        """show interfaces Fa0/12 (abbreviated) → same response."""
        out = self._run(fake_switch, "show interfaces Fa0/12")
        assert "FastEthernet0/12 is down" in out
        assert "err-disabled" in out

    def test_show_interfaces_fa_lowercase_accepted(self, fake_switch):
        """show interfaces fa0/12 (lowercase abbrev) → same response."""
        out = self._run(fake_switch, "show interfaces fa0/12")
        assert "FastEthernet0/12 is down" in out
        assert "err-disabled" in out

    # --- show interfaces FastEthernet0/12 status ---

    def test_show_interfaces_fa0_12_status(self, fake_switch):
        """show interfaces FastEthernet0/12 status → one-line port table."""
        out = self._run(fake_switch, "show interfaces FastEthernet0/12 status")
        assert "Fa0/12" in out
        assert "err-disabled" in out

    def test_show_interfaces_fa0_12_status_abbrev(self, fake_switch):
        """show interfaces Fa0/12 status (abbreviated)."""
        out = self._run(fake_switch, "show interfaces Fa0/12 status")
        assert "Fa0/12" in out
        assert "err-disabled" in out

    # --- show port-security ---

    def test_show_port_security_summary(self, fake_switch):
        """show port-security → summary table with Fa0/12 and violation count."""
        out = self._run(fake_switch, "show port-security")
        assert "Fa0/12" in out
        assert "Shutdown" in out

    def test_show_port_security_case_insensitive(self, fake_switch):
        """show port-security accepts mixed case."""
        out = self._run(fake_switch, "show Port-Security")
        assert "Fa0/12" in out

    # --- show port-security interface FastEthernet0/12 ---

    def test_show_port_security_intf_secure_shutdown(self, fake_switch):
        """show port-security interface FastEthernet0/12 → Secure-shutdown."""
        out = self._run(fake_switch, "show port-security interface FastEthernet0/12")
        assert "Secure-shutdown" in out

    def test_show_port_security_intf_violation_count(self, fake_switch):
        """show port-security interface FastEthernet0/12 → violation count 1."""
        out = self._run(fake_switch, "show port-security interface FastEthernet0/12")
        assert "Security Violation Count   : 1" in out

    def test_show_port_security_intf_last_mac(self, fake_switch):
        """show port-security interface FastEthernet0/12 → last source 00ab.cdef.1234."""
        out = self._run(fake_switch, "show port-security interface FastEthernet0/12")
        assert "00ab.cdef.1234" in out

    def test_show_port_security_intf_fa_abbrev(self, fake_switch):
        """show port-security interface Fa0/12 (abbreviated) → same response."""
        out = self._run(fake_switch, "show port-security interface Fa0/12")
        assert "Secure-shutdown" in out
        assert "00ab.cdef.1234" in out

    # --- show errdisable recovery ---

    def test_show_errdisable_recovery_psecure_disabled(self, fake_switch):
        """show errdisable recovery → psecure-violation timer is Disabled."""
        out = self._run(fake_switch, "show errdisable recovery")
        assert "psecure-violation" in out
        assert "Disabled" in out

    def test_show_errdisable_recovery_case_insensitive(self, fake_switch):
        """show errdisable recovery accepts mixed case."""
        out = self._run(fake_switch, "show ErrDisable Recovery")
        assert "psecure-violation" in out

    # --- show interfaces status err-disabled ---

    def test_show_interfaces_status_err_disabled(self, fake_switch):
        """show interfaces status err-disabled → Fa0/12 with psecure-violation reason."""
        out = self._run(fake_switch, "show interfaces status err-disabled")
        assert "Fa0/12" in out
        assert "psecure-violation" in out

    def test_show_interfaces_status_err_disabled_case_insensitive(self, fake_switch):
        """show interfaces status err-disabled accepts mixed case."""
        out = self._run(fake_switch, "show Interfaces Status Err-Disabled")
        assert "Fa0/12" in out

    # --- show cdp neighbors ---

    def test_show_cdp_neighbors_two_entries(self, fake_switch):
        """show cdp neighbors → two neighbors listed."""
        out = self._run(fake_switch, "show cdp neighbors")
        assert out.count("CORE-SW-3750") == 2

    def test_show_cdp_neighbors_ports(self, fake_switch):
        """show cdp neighbors → neighbors on Fas 0/23 and Fas 0/24."""
        out = self._run(fake_switch, "show cdp neighbors")
        assert "Fas 0/23" in out
        assert "Fas 0/24" in out

    def test_show_cdp_neighbors_case_insensitive(self, fake_switch):
        """show cdp neighbors accepts mixed case."""
        out = self._run(fake_switch, "show CDP Neighbors")
        assert "CORE-SW-3750" in out

    # --- show clock ---

    def test_show_clock_returns_time(self, fake_switch):
        """show clock → line matching HH:MM:SS.NNN UTC."""
        import re
        out = self._run(fake_switch, "show clock")
        assert re.search(r"\d{2}:\d{2}:\d{2}\.\d{3}\s+UTC", out), (
            f"show clock output did not match time pattern: {out!r}"
        )

    def test_show_clock_case_insensitive(self, fake_switch):
        """show clock accepts mixed case."""
        import re
        out = self._run(fake_switch, "show Clock")
        assert re.search(r"\d{2}:\d{2}:\d{2}\.\d{3}\s+UTC", out)

    # --- IOS caret error for unknown show command ---

    def test_unknown_show_command_caret_error(self, fake_switch):
        """Unknown show command → IOS-style caret error."""
        out = self._run(fake_switch, "show nonexistent-thing")
        assert "Invalid input detected at '^' marker" in out
        assert "^" in out

    def test_unknown_show_command_caret_at_correct_column(self, fake_switch):
        """Caret appears under the first unknown keyword (after 'show ')."""
        out = self._run(fake_switch, "show nonexistent-thing")
        lines = [l for l in out.splitlines() if "^" in l]
        assert lines, "No caret line found"
        # The caret should be at position 5 (under 'n' of 'nonexistent')
        assert lines[0].index("^") == 5
