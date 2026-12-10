"""A tiny MaxMind DB (MMDB v2) writer for test fixtures, so tests never need a downloaded database.

It writes an IPv6 tree with IPv4 under ::/96, like DB-IP's files, and only the
data types those files use (maps, strings, unsigned ints). Format reference:
https://maxmind.github.io/MaxMind-DB/
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

METADATA_MARKER = b"\xab\xcd\xefMaxMind.com"
# Integer type codes by width; readers check the metadata's types, so those are given explicitly.
UINT = {16: 5, 32: 6, 64: 9}


class Uint(int):
    """An unsigned int written as a given MMDB width rather than the narrowest that fits."""

    def __new__(cls, value: int, bits: int):
        self = super().__new__(cls, value)
        self.bits = bits
        return self


def _control(kind: int, size: int) -> bytes:
    if size < 29:
        head, extra = size, b""
    elif size < 29 + 256:
        head, extra = 29, bytes([size - 29])
    elif size < 285 + 65536:
        head, extra = 30, (size - 285).to_bytes(2, "big")
    else:
        head, extra = 31, (size - 65821).to_bytes(3, "big")
    if kind <= 7:
        return bytes([(kind << 5) | head]) + extra
    return bytes([head, kind - 7]) + extra


def encode(value: Any) -> bytes:
    """One value in the MMDB data encoding."""
    if isinstance(value, str):
        raw = value.encode()
        return _control(2, len(raw)) + raw
    if isinstance(value, bool):
        raise TypeError("booleans are not needed by the fixtures")
    if isinstance(value, int):
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big") if value else b""
        bits = value.bits if isinstance(value, Uint) else 16 if value < 1 << 16 else 32 if value < 1 << 32 else 64
        kind = UINT[bits]
        return _control(kind, len(raw)) + raw
    if isinstance(value, dict):
        return _control(7, len(value)) + b"".join(encode(str(key)) + encode(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return _control(11, len(value)) + b"".join(encode(item) for item in value)
    raise TypeError(f"cannot encode {type(value).__name__}")


def _bits(network: str) -> str:
    net = ipaddress.ip_network(network)
    if net.version == 4:
        return "0" * 96 + format(int(net.network_address), "032b")[: net.prefixlen]
    return format(int(net.network_address), "0128b")[: net.prefixlen]


def write(path: Path, networks: dict[str, dict[str, Any]], database_type: str = "DBIP-ASN-Lite (compat=GeoLite2-ASN)") -> Path:
    """Write ``networks`` (CIDR -> record) to ``path`` as a 24-bit-record IPv6 MMDB."""
    data = b""
    offsets: dict[bytes, int] = {}
    # Each node is [left, right]; an entry is ("node", index), ("data", offset) or None.
    nodes: list[list[Any]] = [[None, None]]
    for network, record in networks.items():
        blob = encode(record)
        if blob not in offsets:
            offsets[blob] = len(data)
            data += blob
        bits = _bits(network)
        index = 0
        for depth, bit in enumerate(bits):
            side = int(bit)
            if depth == len(bits) - 1:
                nodes[index][side] = ("data", offsets[blob])
                break
            entry = nodes[index][side]
            if entry is None or entry[0] != "node":
                nodes.append([None, None])
                nodes[index][side] = ("node", len(nodes) - 1)
            index = nodes[index][side][1]
    count = len(nodes)

    def record(entry: Any) -> int:
        if entry is None:
            return count
        if entry[0] == "node":
            return entry[1]
        return count + 16 + entry[1]

    tree = b"".join(record(left).to_bytes(3, "big") + record(right).to_bytes(3, "big") for left, right in nodes)
    metadata = {
        "binary_format_major_version": Uint(2, 16),
        "binary_format_minor_version": Uint(0, 16),
        "build_epoch": Uint(1_800_000_000, 64),
        "database_type": database_type,
        "description": {"en": "SM-Elite test fixture"},
        "ip_version": Uint(6, 16),
        "languages": ["en"],
        "node_count": Uint(count, 32),
        "record_size": Uint(24, 16),
    }
    path.write_bytes(tree + b"\x00" * 16 + data + METADATA_MARKER + encode(metadata))
    return path

