"""Network tracker (fork feature: node roles): the network as a whole, from every node's snapshot.

It reads the latest snapshot of each of our nodes, with their roles from
nodes.ini, and works out which hubs each repeater is in. Hub membership is
never configured: a repeater is in a hub while it has an established direct
link to a node whose role is ``hub``. Later fork features (Last heard by
origin, the hub layout) build on this tracker. It has no AMI or web parts,
so it is tested by feeding it snapshots.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .config import NodeInfo

# A snapshot older than this says nothing about the links now. Polls come every
# 0.4-1 s, so this only drops nodes that stopped being polled or keep failing.
STALE_AFTER = 15.0


def _usable(entry: tuple[dict[str, Any], float] | None, now: float) -> dict[str, Any] | None:
    if entry is None:
        return None
    snapshot, seen = entry
    if not snapshot.get("online") or now - seen > STALE_AFTER:
        return None
    return snapshot


def is_established(conn: Mapping[str, Any] | None) -> bool:
    """Whether a link (one of a snapshot's ``conns``) is up: app_rpt's ESTABLISHED, in any case.

    A link still connecting, or retrying a node that's gone, is not.
    """
    return bool(conn) and str(conn.get("state") or "").upper() == "ESTABLISHED"


def _established(snapshot: dict[str, Any]) -> set[str]:
    return {str(conn.get("node")) for conn in snapshot.get("conns") or [] if is_established(conn)}


class NetworkTracker:
    """Hub membership of every repeater, kept current by ``observe``.

    ``roles`` maps each of our nodes to its NodeInfo, in config order; nodes
    with no role are ignored. With no roles at all the tracker is inactive.
    """

    def __init__(self, roles: Mapping[str, NodeInfo]):
        self.hubs = [node for node, info in roles.items() if info.role == "hub"]
        self.repeaters = {node: info for node, info in roles.items() if info.role == "repeater"}
        self.active = bool(self.hubs or self.repeaters)
        self._seen: dict[str, tuple[dict[str, Any], float]] = {}
        self._membership: dict[str, list[str] | None] = {node: None for node in self.repeaters}

    def observe(self, snapshot: dict[str, Any], now: float) -> bool:
        """Take one node's snapshot; True when any repeater's hubs changed."""
        node = str(snapshot.get("node"))
        if node not in self.repeaters and node not in self.hubs:
            return False
        self._seen[node] = (snapshot, now)
        membership = {repeater: self._hubs_now(repeater, now) for repeater in self.repeaters}
        changed = membership != self._membership
        self._membership = membership
        return changed

    def _hubs_now(self, repeater: str, now: float) -> list[str] | None:
        own = _usable(self._seen.get(repeater), now)
        if own is not None:
            linked = _established(own)
            return [hub for hub in self.hubs if hub in linked]
        # The repeater can't be read: ask the hubs whether they have it.
        views = {hub: _usable(self._seen.get(hub), now) for hub in self.hubs}
        found = [hub for hub, view in views.items() if view is not None and repeater in _established(view)]
        if found or (views and all(view is not None for view in views.values())):
            return found
        return None

    def nodes(self) -> list[str]:
        """Every hub and repeater, which the engine polls while anyone watches."""
        return [*self.hubs, *self.repeaters]

    def hubs_of(self, repeater: str) -> list[str] | None:
        """The hubs a repeater is in, in config order: [] for none, None while unknown."""
        hubs = self._membership.get(repeater)
        return list(hubs) if hubs is not None else None

    def repeaters_in(self, hub: str) -> list[str]:
        """The repeaters known to be in a hub, in config order."""
        return [node for node, hubs in self._membership.items() if hubs and hub in hubs]

    def payload(self) -> dict[str, Any]:
        """The ``network`` websocket message body."""
        return {
            "hubs": list(self.hubs),
            "repeaters": {
                node: {"hubs": self.hubs_of(node), "exclusive": info.exclusive}
                for node, info in self.repeaters.items()
            },
        }
