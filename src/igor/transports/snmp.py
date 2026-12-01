"""SNMP transport for Igor.

Provides synchronous GET and WALK over SNMPv2c.

Public API::

    get(device, oid, *, timeout=1, retries=1) -> str
    walk(device, oid, *, row_limit=100, timeout=1, retries=1) -> str
    # No set() — by design (US-4 AC-8)

Community string is read from IGOR_SNMP_COMMUNITY at call time (never logged).

Design notes
------------
* Both functions are synchronous wrappers around asyncio.run() so callers
  do not need to manage an event loop.
* We use the pysnmp v3arch asyncio hlapi: SnmpEngine, CommunityData,
  UdpTransportTarget.create(), get_cmd, next_cmd, ContextData, ObjectType,
  ObjectIdentity.
* walk() issues GETNEXT in a loop, stopping when the returned OID no longer
  starts with the base OID prefix, or when row_limit is reached.
* US-4 AC-8: There is no set() function.  Callers that attempt snmp.set()
  will get AttributeError from Python itself.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import os

from igor.devices import DeviceRecord
from igor.errors import MissingCredentialError, SnmpError


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise MissingCredentialError(
            f"Missing required environment variable: {name}"
        )
    return value


def _run_coro(coro, timeout: float):
    """Run *coro* safely regardless of whether we're inside a running event loop.

    asyncio.run() raises RuntimeError when called from inside a running loop
    (e.g. FastMCP's loop).  In that case we dispatch to a worker thread that
    owns its own event loop.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        def _run_in_thread():
            return asyncio.run(coro)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_run_in_thread)
            return future.result(timeout=timeout + 10)
    else:
        return asyncio.run(coro)


def _oid_starts_with(oid: str, base: str) -> bool:
    """Return True if *oid* is within the *base* subtree."""
    base_parts = base.strip(".").split(".")
    oid_parts = oid.strip(".").split(".")
    if len(oid_parts) < len(base_parts):
        return False
    return oid_parts[: len(base_parts)] == base_parts


def _format_varbind(oid_str: str, value) -> str:
    """Format one OID/value pair as '<oid> = <type>: <value>'."""
    type_name = type(value).__name__
    return f"{oid_str} = {type_name}: {value}"


# ---------------------------------------------------------------------------
# Async core (pysnmp v3arch asyncio hlapi)
# ---------------------------------------------------------------------------

async def _get_async(
    host: str,
    port: int,
    community: str,
    oid: str,
    timeout: float,
    retries: int,
) -> str:
    from pysnmp.hlapi.v3arch.asyncio import (
        SnmpEngine,
        CommunityData,
        UdpTransportTarget,
        ContextData,
        ObjectType,
        ObjectIdentity,
        get_cmd,
    )
    from pysnmp.proto.rfc1905 import NoSuchObject, NoSuchInstance

    engine = SnmpEngine()
    try:
        target = await UdpTransportTarget.create(
            (host, port), timeout=timeout, retries=retries
        )
        err_indication, err_status, err_index, var_binds = await get_cmd(
            engine,
            CommunityData(community, mpModel=1),
            target,
            ContextData(),
            ObjectType(ObjectIdentity(oid)),
            lookupMib=False,
        )

        if err_indication:
            msg = str(err_indication)
            if "timeout" in msg.lower() or "requestTimedOut" in msg.lower() or "No SNMP response" in msg:
                raise SnmpError(f"SNMP timeout on {host}:{port}: {msg}")
            raise SnmpError(f"SNMP error on {host}:{port}: {msg}")

        if err_status:
            raise SnmpError(
                f"SNMP error on {host}:{port}: {err_status.prettyPrint()} "
                f"at index {err_index}"
            )

        if not var_binds:
            raise SnmpError(f"SNMP error on {host}:{port}: empty response for {oid}")

        oid_obj, value = var_binds[0]
        oid_str_ret = str(oid_obj)

        if isinstance(value, (NoSuchObject, NoSuchInstance)):
            raise SnmpError(f"SNMP noSuchObject for OID {oid} on {host}:{port}")

        return _format_varbind(oid_str_ret, value.prettyPrint())
    finally:
        engine.transport_dispatcher.close_dispatcher()


async def _walk_async(
    host: str,
    port: int,
    community: str,
    base_oid: str,
    row_limit: int,
    timeout: float,
    retries: int,
) -> str:
    from pysnmp.hlapi.v3arch.asyncio import (
        SnmpEngine,
        CommunityData,
        UdpTransportTarget,
        ContextData,
        ObjectType,
        ObjectIdentity,
        next_cmd,
    )
    from pysnmp.proto.rfc1905 import EndOfMibView

    engine = SnmpEngine()
    rows: list[str] = []
    truncated = False
    current_oid = base_oid

    try:
        target = await UdpTransportTarget.create(
            (host, port), timeout=timeout, retries=retries
        )

        while True:
            err_indication, err_status, err_index, var_binds = await next_cmd(
                engine,
                CommunityData(community, mpModel=1),
                target,
                ContextData(),
                ObjectType(ObjectIdentity(current_oid)),
                lookupMib=False,
            )

            if err_indication:
                msg = str(err_indication)
                if rows:
                    # We got some rows; a timeout at the end is acceptable if we
                    # went past the end of the MIB.  But if no rows yet, it's an error.
                    break
                if "timeout" in msg.lower() or "requestTimedOut" in msg.lower() or "No SNMP response" in msg:
                    raise SnmpError(f"SNMP timeout on {host}:{port}: {msg}")
                raise SnmpError(f"SNMP error on {host}:{port}: {msg}")

            if err_status:
                # noSuchName (SNMPv1 proxy) means end of MIB for this subtree
                if err_status == 2:
                    break
                raise SnmpError(
                    f"SNMP error on {host}:{port}: {err_status.prettyPrint()}"
                )

            if not var_binds:
                break

            oid_obj, value = var_binds[0]
            returned_oid = str(oid_obj)

            # Stop when we leave the base subtree
            if not _oid_starts_with(returned_oid, base_oid):
                break

            # Stop on endOfMibView
            if isinstance(value, EndOfMibView):
                break

            rows.append(_format_varbind(returned_oid, value.prettyPrint()))
            current_oid = returned_oid

            if len(rows) >= row_limit:
                # Check if more rows exist
                truncated = True
                break

    finally:
        engine.transport_dispatcher.close_dispatcher()

    result = "\n".join(rows)
    if truncated:
        result += f"\n... (truncated at {row_limit} rows)"
    return result


# ---------------------------------------------------------------------------
# Public synchronous API
# ---------------------------------------------------------------------------

def get(
    device: DeviceRecord,
    oid: str,
    *,
    timeout: float = 1.0,
    retries: int = 1,
) -> str:
    """Send an SNMPv2c GET for *oid* on *device* and return the result as text.

    Format: '<oid> = <type>: <value>'

    Raises:
        MissingCredentialError  — IGOR_SNMP_COMMUNITY absent (US-4 AC-1).
        SnmpError               — agent error, noSuchObject, or timeout (US-4 AC-5–7).
    """
    community = _require_env("IGOR_SNMP_COMMUNITY")
    return _run_coro(
        _get_async(device.snmp_host, device.snmp_port, community, oid, timeout, retries),
        timeout=timeout,
    )


def walk(
    device: DeviceRecord,
    oid: str,
    *,
    row_limit: int = 100,
    timeout: float = 1.0,
    retries: int = 1,
) -> str:
    """Walk the OID subtree on *device* and return results as one row per line.

    Stops when the returned OID leaves the *oid* subtree or *row_limit* rows
    have been collected.  Appends '... (truncated at N rows)' when truncated.

    Raises:
        MissingCredentialError  — IGOR_SNMP_COMMUNITY absent.
        SnmpError               — agent error or timeout.
    """
    community = _require_env("IGOR_SNMP_COMMUNITY")
    return _run_coro(
        _walk_async(
            device.snmp_host,
            device.snmp_port,
            community,
            oid,
            row_limit,
            timeout,
            retries,
        ),
        timeout=timeout,
    )

# No set() function — US-4 AC-8: callers that attempt snmp.set() receive
# AttributeError from Python because the attribute simply does not exist.
