"""Manager verbs (fork feature): Move, Add, Remove, Disconnect and Undo on a hub network.

Each verb is planned into a ``Change``: the links to make and the links to
drop, with the node whose AMI login sends each command. Carrying a change out
makes every new link permanently (ilink 13, or 12/18 for a monitor link),
waits until it is established, and only then drops the old links (ilink 11),
so a repeater is never left alone mid-move (ADR 0002).

Which node sends a link command depends on the repeater's ``control`` mode:
``direct`` sends it to the repeater's own login, ``hub`` has the hub dial or
drop the repeater. A link with no repeater on it is sent from the hub the verb
acts on: the hub an outside node is added to, the hub a link is removed from,
or the partner hub being moved or added.

A partner hub (a hub with an ``operator`` tag, ADR 0004) moves like a
repeater: it joins a club hub, leaves it, or visits an outside node. Move and
Add send its links from its own login. Remove sends the drop from the hub it
names (the card the ✕ is on), so removing it from the club hub goes through
the club hub's login, and Undo dials the join again from there. Both hubs are
on the dashboard host's AMI, so either login can send. Its links to repeaters
and outside nodes are its own, so a Move only replaces its links to other
hubs, and never asks first.

Planning reads every node fresh rather than trusting the last poll: nothing
is polled while no page is open. A successful change can be undone by the
same user for a short while; Undo is planned afresh too, and refused when a
repeater the change moved has been moved again since.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .ami import AmiError
from .commands import NODE_RE, ilink
from .config import NodeInfo
from .network import is_established

# The page offers Undo for UNDO_SECONDS; the server keeps it a little longer for slow replies.
UNDO_SECONDS = 10.0
UNDO_KEEP = UNDO_SECONDS + 5.0
CONFIRM_SECONDS = 12.0
CONFIRM_POLL = 0.5
MODE_CODES = {"Transceive": 13, "Monitor": 12, "Local Monitor": 18}


class VerbError(ValueError):
    """The verb can't be done as asked; nothing was sent."""


@dataclass(frozen=True)
class Link:
    """A link between two nodes; ``mode`` is how it is (or was) connected."""

    a: str
    b: str
    mode: str = "Transceive"


@dataclass(frozen=True)
class Step:
    """One link command: ``local`` is the node whose AMI login sends it."""

    local: str
    remote: str
    code: int

    @property
    def command(self) -> str:
        """The ``rpt cmd`` line sent through ``local``'s AMI login."""
        return ilink(self.local, self.code, self.remote)


@dataclass
class Change:
    """What a verb will do. ``confirm`` is a question when it would leave a repeater in no hub.

    ``made`` and ``dropped`` are the links it makes and drops, and ``hubs_after``
    the hubs each repeater or partner hub it touches will be in: what Undo
    checks and reverses.
    An Undo is itself not ``undoable``.
    """

    node: str
    target: str
    message: str
    connects: list[Step] = field(default_factory=list)
    drops: list[Step] = field(default_factory=list)
    confirm: str = ""
    touches: set[str] = field(default_factory=set)
    made: list[Link] = field(default_factory=list)
    dropped: list[Link] = field(default_factory=list)
    hubs_after: dict[str, set[str]] = field(default_factory=dict)
    undoable: bool = True


@dataclass
class Outcome:
    """How carrying out a change went: the commands sent, and the error when it stopped short."""

    ok: bool
    message: str
    commands: list[str]
    error: str = ""


def _number(value: Any, what: str) -> str:
    text = str(value or "").strip()
    if not NODE_RE.fullmatch(text):
        raise VerbError(f"{what} must be a node number")
    return text


def _conns(snapshot: dict | None) -> dict[str, dict]:
    if not snapshot or not snapshot.get("online"):
        return {}
    return {str(conn.get("node")): conn for conn in snapshot.get("conns") or []}


class Verbs:
    """Plans and carries out the verbs for the nodes in ``roles`` (every monitored node, in config order).

    ``run(command, local)`` sends one command through ``local``'s AMI login and
    returns Asterisk's answer; ``read(node)`` polls one node's snapshot now.
    """

    def __init__(
        self,
        roles: Mapping[str, NodeInfo],
        run: Callable[[str, str], Awaitable[str]],
        read: Callable[[str], Awaitable[dict]],
        clock: Callable[[], float] = time.monotonic,
    ):
        self.roles = dict(roles)
        self.hubs = [node for node, info in roles.items() if info.role == "hub"]
        self.repeaters = {node: info for node, info in roles.items() if info.role == "repeater"}
        self.partner_hubs = {node for node in self.hubs if roles[node].operator}
        self.run = run
        self.read = read
        self.clock = clock
        self.confirm_seconds = CONFIRM_SECONDS
        self.confirm_poll = CONFIRM_POLL
        self._undo: dict[str, tuple[float, Change]] = {}
        self._busy: set[str] = set()

    # ---- names and checks ----

    def name(self, node: str) -> str:
        """A node's label, or its number when it has none."""
        info = self.roles.get(node)
        return info.label if info and info.label else node

    def _repeater(self, value: Any) -> str:
        node = _number(value, "the repeater")
        if node not in self.repeaters:
            raise VerbError(f"{node} is not one of the repeaters")
        return node

    def _moves(self, node: str) -> bool:
        """Whether Move applies to the node: one of our repeaters or a partner hub."""
        return node in self.repeaters or node in self.partner_hubs

    def _movable(self, value: Any) -> str:
        node = _number(value, "the node to move")
        if not self._moves(node):
            raise VerbError(f"{node} is not one of the repeaters or partner hubs")
        return node

    def _hub(self, value: Any) -> str:
        node = _number(value, "the hub")
        if node not in self.hubs:
            raise VerbError(f"{node} is not one of the hubs")
        return node

    def _route(self, link: Link, code: int) -> Step:
        """The command for one link, sent where the repeater's control mode says."""
        repeater = link.a if link.a in self.repeaters else link.b if link.b in self.repeaters else None
        if repeater is None:
            return Step(link.a, link.b, code)
        other = link.b if repeater == link.a else link.a
        if self.repeaters[repeater].control == "direct":
            return Step(repeater, other, code)
        if other not in self.hubs:
            raise VerbError(
                f"{self.name(repeater)}'s links are made from the hubs (control = hub), "
                "so it can only join or leave a hub"
            )
        return Step(other, repeater, code)

    def _connect(self, link: Link) -> Step:
        return self._route(link, MODE_CODES.get(link.mode, 13))

    def _drop(self, link: Link) -> Step:
        return self._route(link, 11)

    def _change(self, node: str, target: str, message: str, add: list[Link], drop: list[Link],
                confirm: str = "", hubs_before: Mapping[str, list[str]] | None = None) -> Change:
        """Plan a change; ``hubs_before`` holds the hubs now of each repeater or partner hub it touches."""
        touches = {node, *(end for link in [*add, *drop] for end in (link.a, link.b) if end in self.roles)}
        before = {moved: hubs for moved, hubs in (hubs_before or {}).items() if moved in touches}
        return Change(node, target, message, [self._connect(link) for link in add], [self._drop(link) for link in drop],
                      confirm, touches, list(add), list(drop), self._hubs_after(before, add, drop))

    def _hubs_after(self, before: Mapping[str, list[str]], add: list[Link], drop: list[Link]) -> dict[str, set[str]]:
        """The hubs each repeater or partner hub in ``before`` will be in once these links are made and dropped."""
        def hubs(links: list[Link], node: str) -> set[str]:
            return {end for link in links if node in (link.a, link.b) for end in (link.a, link.b)
                    if end in self.hubs and end != node}

        return {node: (set(now) - hubs(drop, node)) | hubs(add, node) for node, now in before.items()}

    async def _links(self, node: str) -> dict[str, dict]:
        """A node's links now; for a repeater that can't be read, the hubs that hold it."""
        own = _conns(await self.read(node))
        if own or node not in self.repeaters:
            return own
        found = {}
        for hub in self.hubs:
            conn = _conns(await self.read(hub)).get(node)
            if conn is not None:
                found[hub] = conn
        return found

    def _hubs_in(self, links: dict[str, dict]) -> list[str]:
        return [hub for hub in self.hubs if is_established(links.get(hub))]

    async def _linked(self, link: Link) -> bool:
        """Whether the link is there now, up or still connecting, as either of our ends sees it."""
        for end, other in ((link.a, link.b), (link.b, link.a)):
            if end in self.roles and other in await self._links(end):
                return True
        return False

    # ---- the verbs ----

    async def move(self, node: Any, target: Any) -> Change:
        """Put a repeater or a partner hub into a hub or onto an outside node, replacing its hub links.

        With ``exclusive = no`` this adds the link and drops nothing. Links to
        nodes outside the network are left alone; Disconnect drops those.
        """
        node = self._movable(node)
        target = _number(target, "where to move it")
        if target == node or target in self.repeaters:
            raise VerbError("pick a hub or a node outside the network")
        links = await self._links(node)
        if target in links:
            raise VerbError(f"{self.name(node)} is already linked to {self.name(target)}")
        hubs = self._hubs_in(links)
        exclusive = self.roles[node].exclusive
        replaced = [Link(node, hub, links[hub].get("mode") or "Transceive") for hub in hubs] if exclusive else []
        stays = [hub for hub in hubs if not exclusive]
        verb = "Moved" if exclusive else "Added"
        confirm = ""
        if node in self.partner_hubs:
            # Its repeater stays in it wherever it goes, so nothing is stranded.
            verb = "Moved" if replaced else "Added"
        elif hubs and target not in self.hubs and not stays:
            confirm = f"{self.name(node)} will be in no hub. Move it to {target}?"
        return self._change(node, target, f"{verb} {self.name(node)} to {self.name(target)}",
                            [Link(node, target)], replaced, confirm, {node: hubs})

    async def add(self, hub: Any, node: Any) -> Change:
        """Link a node into a hub. One of our repeaters, or a partner hub joining a hub, is moved there instead."""
        hub = self._hub(hub)
        node = _number(node, "the node to add")
        if node == hub:
            raise VerbError("a hub can't be added to itself")
        if self._moves(node):
            return await self.move(node, hub)
        if hub in self.partner_hubs and node in self.hubs:
            return await self.move(hub, node)
        if node in _conns(await self.read(hub)):
            raise VerbError(f"{self.name(node)} is already connected to {self.name(hub)}")
        return self._change(hub, node, f"Added {self.name(node)} to {self.name(hub)}", [Link(hub, node)], [])

    async def remove(self, hub: Any, node: Any) -> Change:
        """Drop one connection from a hub, asking first when it is a repeater's last hub."""
        hub = self._hub(hub)
        node = _number(node, "the node to remove")
        conn = _conns(await self.read(hub)).get(node)
        if conn is None:
            raise VerbError(f"{self.name(node)} is not connected to {self.name(hub)}")
        link = Link(hub, node, conn.get("mode") or "Transceive")
        confirm = ""
        before = {}
        if node in self.repeaters:
            before[node] = self._hubs_in(await self._links(node))
            if not [other for other in before[node] if other != hub]:
                confirm = f"Remove {self.name(node)} from {self.name(hub)}?"
        # A partner hub leaving a hub strands nothing, but Undo checks where it went.
        if node in self.hubs:
            for partner in sorted({hub, node} & self.partner_hubs):
                before[partner] = self._hubs_in(await self._links(partner))
        return self._change(hub, node, f"Removed {self.name(node)} from {self.name(hub)}", [], [link], confirm, before)

    async def disconnect(self, repeater: Any) -> Change:
        """Drop all of a repeater's links: every one with ``direct`` control, its hubs with ``hub``."""
        repeater = self._repeater(repeater)
        links = await self._links(repeater)
        direct = self.repeaters[repeater].control == "direct"
        dropped = [
            Link(repeater, other, conn.get("mode") or "Transceive")
            for other, conn in links.items()
            if NODE_RE.fullmatch(other) and (direct or other in self.hubs)
        ]
        if not dropped:
            raise VerbError(f"{self.name(repeater)} has no links to drop")
        hubs = self._hubs_in(links)
        confirm = f"Disconnect {self.name(repeater)}? It will be in no hub." if hubs else ""
        return self._change(repeater, "", f"Disconnected {self.name(repeater)}", [], dropped, confirm, {repeater: hubs})

    async def undo(self, user: str) -> Change:
        """Undo the user's last change while it is fresh, planned against the links now.

        Refused when a repeater or partner hub the change moved is no longer in
        the hubs it left it in: someone has moved it since. Links it made that are gone
        are not dropped again, nor dropped links that are back made again.
        Asks first when it would leave a repeater in no hub. Carrying it out
        uses it up.
        """
        kept = self._undo.get(user)
        if kept is None or self.clock() > kept[0]:
            raise VerbError("there is nothing to undo")
        done = kept[1]
        hubs_now = {}
        for moved, expected in done.hubs_after.items():
            hubs_now[moved] = self._hubs_in(await self._links(moved))
            if set(hubs_now[moved]) != expected:
                where = ", ".join(self.name(hub) for hub in hubs_now[moved]) or "no hub"
                raise VerbError(f"{self.name(moved)} has changed since (now in {where}), so it was not undone")
        add = [link for link in done.dropped if not await self._linked(link)]
        drop = [link for link in done.made if await self._linked(link)]
        if not add and not drop:
            raise VerbError("there is nothing left to undo")
        message = f"Undid: {done.message[0].lower()}{done.message[1:]}"
        change = self._change(done.node, done.target, message, add, drop, hubs_before=hubs_now)
        stranded = [repeater for repeater, hubs in hubs_now.items()
                    if repeater in self.repeaters and hubs and not change.hubs_after.get(repeater, hubs)]
        if stranded:
            change.confirm = f"Undo leaves {self.name(stranded[0])} in no hub. Undo anyway?"
        change.touches |= done.touches
        change.undoable = False
        return change

    # ---- carrying a change out ----

    async def carry_out(self, change: Change, user: str) -> Outcome:
        """Send a planned change for ``user``; a success becomes that user's Undo, replacing the last.

        Raises VerbError while another change to one of its nodes is still running.
        """
        busy = sorted(self._busy & change.touches, key=list(self.roles).index)
        if busy:
            raise VerbError(f"a change to {self.name(busy[0])} is still running")
        self._busy |= change.touches
        try:
            outcome = await self._send_change(change)
        finally:
            self._busy -= change.touches
        self._undo.pop(user, None)
        if outcome.ok and change.undoable:
            self._undo[user] = (self.clock() + UNDO_KEEP, change)
        return outcome

    async def _send(self, step: Step, sent: list[str]) -> str:
        """Asterisk's error for the command, or "" when it was accepted."""
        command = step.command
        sent.append(command)
        try:
            reply = await self.run(command, step.local)
        except AmiError as exc:
            return str(exc) or "Asterisk did not answer"
        first = reply.strip().splitlines()[0] if reply.strip() else ""
        return first[7:] or "command was rejected" if first.startswith("Error: ") else ""

    async def _comes_up(self, step: Step) -> bool:
        """Whether the link a connect step made is established within ``confirm_seconds``."""
        deadline = self.clock() + self.confirm_seconds
        while True:
            try:
                if is_established(_conns(await self.read(step.local)).get(step.remote)):
                    return True
            except AmiError:
                pass
            if self.clock() >= deadline:
                return False
            await asyncio.sleep(self.confirm_poll)

    async def _send_change(self, change: Change) -> Outcome:
        sent: list[str] = []
        for step in change.connects:
            error = await self._send(step, sent)
            if error:
                return Outcome(False, change.message, sent, f"{self.name(step.local)} refused the link: {error}. Nothing was dropped.")
            if not await self._comes_up(step):
                # A permanent link keeps redialing, so take it back rather than let it land later.
                await self._send(Step(step.local, step.remote, 11), sent)
                return Outcome(False, change.message, sent,
                               f"The link from {self.name(step.local)} to {self.name(step.remote)} did not come up "
                               f"within {self.confirm_seconds:.0f} s. It was cancelled and nothing was dropped.")
        for step in change.drops:
            error = await self._send(step, sent)
            if error:
                kept = " The new link is up, so it is now on both." if change.connects else ""
                return Outcome(False, change.message, sent,
                               f"{self.name(step.local)} could not drop {self.name(step.remote)}: {error}.{kept}")
        return Outcome(True, change.message, sent)
