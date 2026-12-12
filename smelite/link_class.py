"""Link classes by direction (fork feature, arakasi1/sm-elite#72): who is at the far end of a link.

Every link gets a class from its far end and its direction, as app_rpt reports
it for each connection (``OUT`` when this node dialed, ``IN`` when the far end
did), in this order:

- Partner: the far end is a hub or repeater with an operator tag.
- Club: the far end is another of the site's own nodes.
- Linked: otherwise, when the link is outgoing from a hub or repeater: an
  outside node it is visiting, such as a net.
- Member: otherwise, when the far end is in a club hub's allowlist, node or
  callsign, exact match.
- Visitor: everyone else.

``ClassRule`` is the rule itself, with one site's nodes and allowlists
(``ClassRule.for_site`` builds it from the settings). It needs no live
snapshot, so anything that knows the far end and the direction can ask it;
``classify`` asks it with the nodes given one by one. ``LinkClasses``
applies it to the polls: a link's class is decided when it is first seen
established and stays with it until the link drops. A site with no roles has
no hubs or repeaters, so nothing is ever Linked there, and its pages get no
classes at all. The allowlists are read only with connection history on, so
without it nobody is a Member.

A Linked link also carries ``linked``, how many nodes sit behind it
(arakasi1/sm-elite#79): the page reads "1983 (+113 linked)". app_rpt reports
only the dialer's whole tree (``LinkedNodes``, the card's "N linked"), never
per link, so ``behind`` takes from it every node the dialer reaches some other
way: its other links, and our own nodes' links beyond them. Outside nodes'
own trees can't be told apart, so a dialer with two outside links that each
lead somewhere counts both trees behind each.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .network import is_established

if TYPE_CHECKING:
    from .config import Settings

CLUB, PARTNER, LINKED, MEMBER, VISITOR = "club", "partner", "linked", "member", "visitor"
CLASSES = (CLUB, PARTNER, LINKED, MEMBER, VISITOR)
# What app_rpt shows for a link this node dialed. Anything else (IN, or nothing) counts as incoming.
OUTGOING = "OUT"


@dataclass
class ClassRule:
    """The rule with one site's nodes.

    ``ours`` is every node the site configures, ``partners`` its hubs and
    repeaters with an operator tag, ``dialers`` the nodes whose outgoing links
    are Linked (the hubs and repeaters), and ``members`` the club hubs'
    allowlist entries (upper case), replaced by ``set_members`` as they are reread.
    """

    ours: frozenset[str]
    partners: frozenset[str]
    dialers: frozenset[str]
    members: set[str] = field(default_factory=set)

    @classmethod
    def for_site(cls, settings: Settings, members: Iterable[str] = ()) -> ClassRule:
        """The rule for a site's settings: its nodes, operator tags, hubs and repeaters."""
        ours = settings.display_order()
        infos = {node: settings.node_info(node) for node in ours}
        dialers = frozenset(node for node, info in infos.items() if info.role in ("hub", "repeater"))
        return cls(
            ours=frozenset(ours),
            partners=frozenset(node for node in dialers if infos[node].operator),
            dialers=dialers,
            members={entry.upper() for entry in members},
        )

    def set_members(self, members: Iterable[str]) -> None:
        """The allowlists, reread: whose entries (any case) make a Member from now on."""
        self.members = {entry.upper() for entry in members}

    def classify(self, node: str, remote: str, direction: str) -> str:
        """The class of a link on ``node`` with ``remote`` at the far end, dialed in ``direction``."""
        if remote in self.partners:
            return PARTNER
        if remote in self.ours:
            return CLUB
        if node in self.dialers and direction == OUTGOING:
            return LINKED
        if remote.upper() in self.members:
            return MEMBER
        return VISITOR


def classify(
    node: str, remote: str, direction: str, *, ours: Collection[str], partners: Collection[str],
    members: Collection[str], dialers: Collection[str] = (),
) -> str:
    """``ClassRule.classify`` with the site's nodes given one by one (``members`` upper case)."""
    return ClassRule(frozenset(ours), frozenset(partners), frozenset(dialers), set(members)).classify(node, remote, direction)


class LinkClasses:
    """Each live link's class, decided when it is first seen established and kept until it drops."""

    def __init__(self, rule: ClassRule):
        self.rule = rule
        # node -> {remote: class} for its established links.
        self._fixed: dict[str, dict[str, str]] = {}
        # node -> {remote: nodes behind it} for its Linked links.
        self._behind: dict[str, dict[str, int]] = {}

    def observe(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Take one poll; the snapshot with ``class`` on each established link.

        A failed poll says nothing about the links, so it changes nothing.
        """
        node = str(snapshot.get("node"))
        if not snapshot.get("online"):
            return snapshot
        before = self._fixed.get(node, {})
        now: dict[str, str] = {}
        conns = []
        for conn in snapshot.get("conns") or []:
            remote = str(conn.get("node") or "")
            if remote and is_established(conn):
                now[remote] = before.get(remote) or self.rule.classify(node, remote, str(conn.get("direction") or ""))
                conn = {**conn, "class": now[remote]}
            conns.append(conn)
        self._fixed[node] = now
        # Fork feature (linked wording): the nodes behind each Linked link, counted afresh every poll.
        self._behind[node] = {
            remote: self.behind(node, remote, int(snapshot.get("linked") or 0))
            for remote, name in now.items() if name == LINKED
        }
        conns = [
            {**conn, "linked": self._behind[node][str(conn.get("node"))]}
            if str(conn.get("node")) in self._behind[node] else conn
            for conn in conns
        ]
        return {**snapshot, "conns": conns}

    def behind(self, node: str, remote: str, total: int) -> int:
        """How many of the ``total`` nodes ``node`` reaches sit behind its link to ``remote``.

        Every node reached some other way is taken off: ``node``'s other
        established links, and everything beyond those that are our own nodes,
        through their links as last polled.
        """
        others = [other for other in self._fixed.get(node, {}) if other != remote]
        seen = {node, remote, *others}
        queue = deque(other for other in others if other in self._fixed)
        while queue:
            for there in self._fixed[queue.popleft()]:
                if there not in seen:
                    seen.add(there)
                    if there in self._fixed:
                        queue.append(there)
        return max(0, total - (len(seen) - 1))

    def of(self, node: str, remote: str) -> str:
        """The class of the link from ``node`` to ``remote``, or "" when it isn't up."""
        return self._fixed.get(node, {}).get(remote, "")

    def behind_of(self, node: str, remote: str) -> int | None:
        """How many nodes sit behind the Linked link from ``node`` to ``remote``; None when it isn't one."""
        return self._behind.get(node, {}).get(remote)
