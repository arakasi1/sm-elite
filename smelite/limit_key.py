"""Fork fix (per-network limits, arakasi1/sm-elite#64): which client addresses count as one client.

A client given an IPv6 /64 can use any address in it, so limits that count by
address (the failed-attempt limiter, the limited view's live-connection cap)
count an IPv6 client by its /64 instead. Records such as the action log keep
the full address; only the counting uses the key.
"""

from __future__ import annotations

import ipaddress

# The prefix one IPv6 client is assumed to hold. Fixed, not a setting.
IPV6_PREFIX = 64


def limit_key(address: str) -> str:
    """The key a per-client limit counts ``address`` under.

    IPv6 keys as its /64, IPv4 (and IPv4-mapped IPv6) as the IPv4 address.
    Anything else, including a scoped IPv6 address, keys as given, so an odd
    value is still counted and never raises.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv4Address):
        return str(parsed)
    if parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    if parsed.scope_id:
        return address
    return str(ipaddress.IPv6Network((parsed, IPV6_PREFIX), strict=False))
