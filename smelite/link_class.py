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
"""

from __future__ import annotations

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
        return {**snapshot, "conns": conns}

    def of(self, node: str, remote: str) -> str:
        """The class of the link from ``node`` to ``remote``, or "" when it isn't up."""
        return self._fixed.get(node, {}).get(remote, "")
