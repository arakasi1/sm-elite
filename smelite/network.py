"""Network tracker (fork feature: node roles): the network as a whole, from every node's snapshot.

It reads the latest snapshot of each of our nodes, with their roles from
nodes.ini, and works out which hubs each repeater is in. Hub membership is
never configured: a repeater is in a hub while it has an established direct
link to a node whose role is ``hub``. Later fork features (Last heard by
origin, the hub layout) build on this tracker. It has no AMI or web parts,
so it is tested by feeding it snapshots.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Callable, Collection, Mapping, Sequence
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

    # Fork feature (repeater strip and hub cards): who each hub carries now,
    # and which repeaters are out of the ordinary. Kept apart from membership.

    def on_air(self, hub: str, now: float) -> list[dict[str, Any]]:
        """Where the audio a hub carries now comes from, one entry per talker.

        Audio a hub hears from one of our nodes is followed back to its origin:
        a repeater's own receiver (``kind`` "rf") or a link from a node we don't
        watch (``kind`` "link", with that link's description). When one of our
        nodes is keyed but shows no source yet, it is named as a "link" itself.
        """
        snapshot = _usable(self._seen.get(hub), now)
        if snapshot is None:
            return []
        origins: list[dict[str, Any]] = []
        self._trace(hub, snapshot, None, now, {hub}, origins)
        return origins

    def _trace(self, node: str, snapshot: dict[str, Any], came_from: str | None, now: float,
               seen: set[str], origins: list[dict[str, Any]]) -> bool:
        """Add the origins of what ``node`` hears to ``origins``; True when it hears any."""
        def add(origin: str, kind: str, desc: str = "") -> None:
            if all(item["node"] != origin for item in origins):
                origins.append({"node": origin, "kind": kind, "desc": desc})

        heard = bool(snapshot.get("rx_keyed"))
        if heard:
            add(node, "rf")
        for conn in snapshot.get("conns") or []:
            other = str(conn.get("node"))
            if not conn.get("ptt") or other == came_from:
                continue
            ours = other in self.repeaters or other in self.hubs
            if ours and other in seen:
                continue
            behind = _usable(self._seen.get(other), now) if ours else None
            heard = True
            if behind is not None:
                seen.add(other)
                if self._trace(other, behind, node, now, seen, origins):
                    continue
            add(other, "link", str(conn.get("desc") or ""))
        return heard

    def live_view(self, now: float, last_over: Callable[[str, str], float | None] | None = None) -> dict[str, Any]:
        """The ``network_view`` websocket message body: each hub's talkers, and the repeaters that need a card.

        Given ``last_over(hub, node)`` (fork feature: not since joining), it also
        has ``last_over``: for each hub, its links with no over since they joined
        and when that node's last over on the hub ended, where there was one.
        """
        view = {
            "on_air": {hub: self.on_air(hub, now) for hub in self.hubs},
            "cards": [repeater for repeater in self.repeaters if self.needs_card(repeater, now)],
        }
        if last_over is not None:
            view["last_over"] = {hub: self._quiet_links(hub, now, last_over) for hub in self.hubs}
        return view

    def _quiet_links(self, hub: str, now: float, last_over: Callable[[str, str], float | None]) -> dict[str, float]:
        snapshot = _usable(self._seen.get(hub), now)
        found: dict[str, float] = {}
        for conn in (snapshot or {}).get("conns") or []:
            node = str(conn.get("node"))
            since = conn.get("since_unkey")
            if conn.get("ptt") or (since is not None and float(since) >= 0):
                continue
            ended = last_over(hub, node)
            if ended is not None:
                found[node] = round(ended, 1)
        return found

    def needs_card(self, repeater: str, now: float) -> bool:
        """True unless the repeater sits plainly in its hub: then its tile says it all.

        Its full card shows while it can't be read, is in no hub, is in several
        hubs when it should be in one, or has any link that isn't an
        established link to a hub (an outside node, a link still connecting).
        With no fresh poll at all (polling resumes as a page opens) there is
        nothing to say yet, so no card.
        """
        entry = self._seen.get(repeater)
        if entry is None or now - entry[1] > STALE_AFTER:
            return False
        own = _usable(entry, now)
        if own is None:
            return True
        hubs = [hub for hub in self.hubs if hub in _established(own)]
        if not hubs or (len(hubs) > 1 and self.repeaters[repeater].exclusive):
            return True
        return any(
            str(conn.get("node")) not in self.hubs or not is_established(conn)
            for conn in own.get("conns") or []
        )


# Last heard by origin (fork feature): every watched node stores its own key-ups,
# so one key-up on a linked network is stored once per node that heard it. These
# group them into transmissions when Last heard is read (ADR 0001).

# Link timers are exact. A local receiver counted from polls (no role, or a repeater whose key
# events aren't coming; fork feature: exact key-ups) is only seen keyed at a poll, so an origin
# can start up to a poll late against its echoes, and an event-timed one by network lag.
ECHO_SLACK = 1.0
KERCHUNK_SECONDS = 1.5


def is_echo(row: Mapping[str, Any], watched: set[str]) -> bool:
    """A key-up whose audio came over a link from another of our nodes."""
    return row.get("kind") != "local" and str(row.get("source")) in watched


def _span(row: Mapping[str, Any], now: float) -> tuple[float, float]:
    ended = row.get("ended")
    return float(row["started"]), float(ended) if ended is not None else now


class _ByTime:
    """Rows sorted by start, to find those overlapping a span without scanning them all."""

    def __init__(self, rows: Sequence[Mapping[str, Any]], now: float):
        self.now = now
        self.rows = sorted(rows, key=lambda row: float(row["started"]))
        self.starts = [float(row["started"]) for row in self.rows]
        self.longest = max((end - start for start, end in (_span(row, now) for row in self.rows)), default=0.0)

    def overlapping(self, start: float, end: float) -> list[Mapping[str, Any]]:
        """The rows whose span meets [start, end]."""
        first = bisect_left(self.starts, start - self.longest)
        last = bisect_right(self.starts, end)
        return [row for row in self.rows[first:last] if _span(row, self.now)[1] >= start]


def _by_key(rows: Sequence[Mapping[str, Any]], key: str, now: float) -> dict[str, _ByTime]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row[key]), []).append(row)
    return {name: _ByTime(group, now) for name, group in grouped.items()}


def _orphans(rows: Sequence[Mapping[str, Any]], echoes: Sequence[Mapping[str, Any]], now: float) -> list[Mapping[str, Any]]:
    """Echoes with no row on their source node around them: that node wasn't read, so they stand alone.

    A live echo gets ECHO_SLACK to be joined, since its origin can show up a poll late.
    """
    by_node = _by_key(rows, "node", now)
    found = []
    for echo in echoes:
        start, end = _span(echo, now)
        if echo.get("ended") is None and now - start < ECHO_SLACK:
            continue
        source = by_node.get(str(echo["source"]))
        if source is None or not source.overlapping(start - ECHO_SLACK, end + ECHO_SLACK):
            found.append(echo)
    return found


def transmissions(
    rows: Sequence[Mapping[str, Any]],
    watched: Sequence[str],
    hubs: Sequence[str] = (),
    *,
    now: float,
    kerchunk_seconds: float = KERCHUNK_SECONDS,
    repeaters: Collection[str] | None = None,
) -> list[dict[str, Any]]:
    """Group per-node key-ups (``Keyup.as_dict`` rows, stored or live) into transmissions.

    Each origin (a local receiver, or a link from a node we don't watch) is one
    transmission. A key-up whose source is another watched node is an echo: it
    is not a row of its own, and adds its node to ``heard_on`` of every
    transmission it overlaps that reached its source. An echo with no row on
    its source node around it (that node couldn't be read) is shown as its own
    transmission instead, as it was before echoes were merged. ``hubs`` is the
    origin's own node when it is a hub, else the hubs that heard the origin
    directly. ``repeaters`` limits kerchunks to those nodes (None: any node).
    Rows keep the origin's fields, newest first.
    """
    ours = set(watched)
    rank = {node: index for index, node in enumerate(watched)}
    echoes = [row for row in rows if is_echo(row, ours)]
    alone = {id(row) for row in _orphans(rows, echoes, now)}
    # Echoes by the node they came from, so each origin only looks at the ones around it.
    by_source = _by_key(echoes, "source", now)
    found = []
    for origin in rows:
        if is_echo(origin, ours) and id(origin) not in alone:
            continue
        start, end = _span(origin, now)
        start, end = start - ECHO_SLACK, end + ECHO_SLACK
        home = str(origin["node"])
        heard = [home]
        direct = {home}
        # Follow the audio outward: the nodes that heard the origin, then those that heard them.
        reached = deque([home])
        while reached:
            source = reached.popleft()
            index = by_source.get(source)
            for echo in index.overlapping(start, end) if index is not None else ():
                node = str(echo["node"])
                if node in heard:
                    continue
                heard.append(node)
                if source == home:
                    direct.add(node)
                reached.append(node)
        item = dict(origin)
        item["heard_on"] = [home, *sorted(heard[1:], key=lambda node: rank.get(node, len(rank)))]
        # A talker on a hub is in that hub, even when other hubs are linked to it.
        item["hubs"] = [home] if home in hubs else [hub for hub in hubs if hub in direct]
        item["kerchunk"] = is_kerchunk(origin, kerchunk_seconds, repeaters)
        found.append(item)
    found.sort(key=lambda item: item["started"], reverse=True)
    return found


def is_kerchunk(row: Mapping[str, Any], threshold: float = KERCHUNK_SECONDS, repeaters: Collection[str] | None = None) -> bool:
    """A finished local-receiver key-up shorter than the threshold, on one of ``repeaters`` when given.

    With node roles only a repeater's input can kerchunk; without them, any node's.
    """
    if repeaters is not None and str(row.get("node")) not in repeaters:
        return False
    return row.get("kind") == "local" and not row.get("live") and float(row.get("seconds") or 0) < threshold
