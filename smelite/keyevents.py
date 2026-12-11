"""Exact RF key-ups from app_rpt's AMI key events (fork feature: exact key-ups).

A poll only sees a repeater's receiver keyed if it lands while the key-up
lasts, so short key-ups, the kerchunks most of all, slip between polls.
app_rpt sends an ``RPT_RXKEYED`` event (``EventValue`` 1, then 0) on every
change to a login with ``read = call`` that logs in with ``Events: call``,
kerchunk-filtered key-ups included. ``KeyListener`` keeps one such session per
AMI host that serves an event-enabled repeater and turns each 1 → 0 pair into
a local key-up, timed by SM-Elite's clock when each event arrives
(``LastKeyedTime`` only moves for key-ups that pass app_rpt's kerchunk filter).

One owner per key-up: ``KeyEvents`` decides, per node, whether the listener or
the poll starts and ends the node's local key-up. Both work on the same open
record in ``history.KeyTracker`` (``open[(node, LOCAL)]``), so a change of
owner never drops or splits one:

- while a node's session is up and receiving, it is in ``KeyTracker.listened``
  and polls neither start nor end listener-owned (``Keyup.events``) key-ups;
- a key-up the poll had open when the session came up stays the poll's until it ends;
- when the session drops, its open key-up passes to the poll, which carries it
  on if it still sees RX and otherwise ends it at the drop;
- a login without ``read = call`` is accepted but gets no events: polls that
  see RX the session never reported mark it deaf until the session reconnects.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from .ami import RETRY_AFTER, AmiClient, AmiError, AmiPool
from .history import LOCAL, LOCAL_DESC, KeyTracker, Keyup

if TYPE_CHECKING:
    from .config import Settings

log = logging.getLogger(__name__)

# An RX 1 this soon after the same node's 0 continues that key-up (COS bounce). Fixed by design.
DEBOUNCE = 0.1
# A session that has sent nothing for a node is taken for a login without read = call once polls
# have seen RX it never reported for this long: longer than any event could lag a poll.
DEAF_AFTER = 1.0
# With nothing read for this long the session sends a Ping; with no answer for as long again it is dropped.
IDLE_PING = 20.0


def parse_message(raw: str) -> dict[str, str]:
    """An AMI message's fields, keys lowercased; the first of a repeated key wins."""
    fields: dict[str, str] = {}
    for line in raw.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields.setdefault(key.strip().lower(), value.strip())
    return fields


@dataclass
class _Suspect:
    """RX that polls saw and the session never reported: when they first and last saw it, and saw it end."""

    first: float
    last: float
    low: float | None = None


class KeyEvents:
    """Who owns each event-enabled repeater's local key-up, and the key-ups its events make.

    Every method takes the time its input arrived and returns the key-ups it
    finished, for the caller to store like polled ones. It never waits.
    """

    def __init__(self, tracker: KeyTracker, nodes: Iterable[str]) -> None:
        self.tracker = tracker
        self.nodes = frozenset(nodes)
        # Nodes whose session is up (deaf or not).
        self._session: set[str] = set()
        # Per session: nodes it sent any event for, and any RX event for.
        self._heard: set[str] = set()
        self._rx_heard: set[str] = set()
        # Per session: nodes a poll saw with RX low, so a later RX rise happened during the session.
        self._low: set[str] = set()
        # RX that polls saw and the session never reported (deaf check).
        self._suspect: dict[str, _Suspect] = {}
        # The 0 that may end a listener-owned key-up, once DEBOUNCE passes with no 1.
        self._zero: dict[str, float] = {}
        # A 0 that ended nothing of the listener's: when RX dropped under a poll-owned key-up.
        self._lone_zero: dict[str, float] = {}
        # Key-ups handed to the poll at a drop, which end at the drop unless the next poll sees RX.
        self._handed: dict[str, Keyup] = {}
        self._warned: set[str] = set()
        # Nodes whose last poll answered since their last session ended (KeyListener's after_poll).
        self.online: set[str] = set()

    def up(self, nodes: Iterable[str], now: float) -> list[Keyup]:
        """A session for ``nodes`` logged in: the listener follows them from their next 1."""
        for node in set(nodes) & self.nodes:
            self._forget(node)
            self._session.add(node)
            self.tracker.listened.add(node)
        return []

    def down(self, nodes: Iterable[str], now: float) -> list[Keyup]:
        """The session for ``nodes`` failed: their open key-ups pass to the poll."""
        finished: list[Keyup] = []
        for node in set(nodes) & self.nodes:
            finished += self._settle(node, now, force=True)
            self._session.discard(node)
            # The next session waits for a poll to log in again first.
            self.online.discard(node)
            suspect = self._suspect.get(node)
            if suspect is not None and node in self.tracker.listened:
                # RX the polls saw and nobody counted yet: the poll's now.
                finished += self._polled(node, suspect, now)
            self.tracker.listened.discard(node)
            self._forget(node)
            keyup = self._open(node)
            if keyup is not None and (keyup.events or suspect is not None):
                keyup.events = False
                keyup.seen = max(keyup.seen, now)
                self._handed[node] = keyup
        return finished

    def event(self, fields: dict[str, str], now: float) -> tuple[list[Keyup], bool]:
        """One AMI event: key-ups it finished, and whether the live set changed."""
        node = fields.get("node", "")
        if node not in self._session:
            return [], False
        finished = self._settle(node, now)
        self._heard.add(node)
        suspect = self._suspect.pop(node, None)
        # TX events (RPT_TXKEYED, RPT_ETXKEYED: IDs, telemetry, repeat) never make key-ups.
        if fields.get("event", "").upper() != "RPT_RXKEYED" or node not in self.tracker.listened:
            return finished, bool(finished)
        self._rx_heard.add(node)
        value = fields.get("eventvalue", "")
        keyup = self._open(node)
        if value == "1":
            if keyup is not None and keyup.events:
                # Within DEBOUNCE of its 0 (else _settle ended it), or a repeated 1: the same key-up.
                self._zero.pop(node, None)
                keyup.seen = now
                return finished, bool(finished)
            lone = self._lone_zero.pop(node, None)
            if keyup is not None and lone is None:
                # The poll saw this key-up a moment before its 1 came: the same key-up, now the listener's.
                keyup.events = True
                keyup.seen = now
                return finished, bool(finished)
            if keyup is not None:
                # The poll's key-up from before the session: RX dropped and came back between polls.
                finished.append(self._end(keyup, lone))
            # A 1 that lagged the poll that saw RX starts where that poll saw it.
            started = suspect.first if suspect is not None and suspect.low is None else now
            self._start(node, started, now, events=True)
            return finished, True
        if value == "0":
            if keyup is not None and keyup.events:
                self._zero.setdefault(node, now)
            else:
                # A leading 0, or RX dropping under a poll-owned key-up: it ends nothing here.
                self._lone_zero[node] = now
        return finished, bool(finished)

    def settle(self, now: float) -> list[Keyup]:
        """End the key-ups whose 0 is more than DEBOUNCE old."""
        finished: list[Keyup] = []
        for node in list(self._zero):
            finished += self._settle(node, now)
        return finished

    def pending(self) -> float | None:
        """When the earliest key-up waiting out its DEBOUNCE can be ended, if any."""
        return min(self._zero.values(), default=None)

    def before_poll(self, snapshot: dict[str, Any], now: float) -> list[Keyup]:
        """Hand over between the listener and a poll, before ``KeyTracker.observe`` sees it."""
        finished = self.settle(now)
        node = str(snapshot.get("node"))
        if node not in self.nodes:
            return finished
        if not snapshot.get("online"):
            self.online.discard(node)
            return finished
        self.online.add(node)
        rx = bool(snapshot.get("rx_keyed"))
        keyup = self._open(node)
        handed = self._handed.pop(node, None)
        if keyup is not None and handed is keyup and not rx:
            # No RX at the first good poll after the drop: it ended at the drop.
            finished.append(self._end(keyup, max(keyup.started, keyup.seen)))
            keyup = None
        if node not in self.tracker.listened:
            return finished
        if rx and keyup is None and node not in self._low and node not in self._rx_heard:
            # RX was already keyed when the session came up: the poll owns that key-up until it ends,
            # unless its 1 turns out to be on the way (event takes it over).
            self._start(node, now, now)
        elif node not in self._heard:
            suspect = self._suspect.get(node)
            if suspect is None:
                if rx and keyup is None and node in self._low:
                    self._suspect[node] = _Suspect(now, now)
            else:
                if rx and suspect.low is None:
                    suspect.last = now
                elif not rx and suspect.low is None:
                    suspect.low = now
                if now - suspect.first >= DEAF_AFTER:
                    finished += self._deaf(node, suspect)
        if not rx and node in self.tracker.listened:
            self._low.add(node)
        return finished

    def _deaf(self, node: str, suspect: _Suspect) -> list[Keyup]:
        """RX came and the session said nothing: no ``read = call``. Polls count the node until it reconnects."""
        self.tracker.listened.discard(node)
        self._suspect.pop(node, None)
        if node not in self._warned:
            self._warned.add(node)
            log.warning(
                "key events: %s keyed RX but its AMI session sent no event; does its login lack read = call? "
                "Counting its key-ups from polls until the session reconnects", node,
            )
        # The key-up that showed it, counted once, as the polls saw it.
        return self._polled(node, suspect, suspect.last)

    def _polled(self, node: str, suspect: _Suspect, seen: float) -> list[Keyup]:
        """The key-up polls saw under suspicion: finished if they saw it end, else open for the poll."""
        if self._open(node) is not None:
            return []
        if suspect.low is not None:
            return [Keyup(node=node, source=LOCAL, desc=LOCAL_DESC, started=suspect.first, ended=suspect.low)]
        self._start(node, suspect.first, seen)
        return []

    def _start(self, node: str, started: float, seen: float, events: bool = False) -> None:
        self.tracker.open[(node, LOCAL)] = Keyup(
            node=node, source=LOCAL, desc=LOCAL_DESC, started=started, seen=seen, events=events,
        )

    def _settle(self, node: str, now: float, force: bool = False) -> list[Keyup]:
        zero = self._zero.get(node)
        if zero is None or (not force and now - zero <= DEBOUNCE):
            return []
        del self._zero[node]
        keyup = self._open(node)
        if keyup is None or not keyup.events:
            return []
        return [self._end(keyup, zero)]

    def _end(self, keyup: Keyup, ended: float) -> Keyup:
        keyup.ended = max(keyup.started, ended)
        del self.tracker.open[(keyup.node, LOCAL)]
        return keyup

    def _open(self, node: str) -> Keyup | None:
        return self.tracker.open.get((node, LOCAL))

    def _forget(self, node: str) -> None:
        """Drop what one session learned about ``node``."""
        for found in (self._heard, self._rx_heard, self._low):
            found.discard(node)
        for marks in (self._suspect, self._zero, self._lone_zero):
            marks.pop(node, None)


class EventSession(Protocol):
    """A logged-in session that delivers events: AMI's, or the hub demo's."""

    async def read(self, timeout: float) -> str: ...

    async def ping(self) -> None: ...

    def close(self) -> None: ...


class _AmiSession:
    def __init__(self, client: AmiClient) -> None:
        self.client = client

    async def read(self, timeout: float) -> str:
        return await self.client.read(timeout)

    async def ping(self) -> None:
        # Written, never awaited as a request: the reply is read with the events.
        self.client.writer.write(b"Action: Ping\r\n\r\n")
        await self.client.writer.drain()

    def close(self) -> None:
        self.client.abort()


async def connect_ami(login: dict[str, Any]) -> EventSession:
    """Log in to ``login`` with events on."""
    client = await AmiClient.connect(login["host"], int(login["port"]), login["user"], login["password"], events="call")
    return _AmiSession(client)


Publish = Callable[[list[Keyup], bool, float], Awaitable[None]]


class KeyListener:
    """One long-lived event session per AMI host serving event-enabled repeaters.

    ``hosts`` pairs each login with its nodes (a ``multinodes`` stanza's
    repeaters share one). Events go to ``KeyEvents`` by their ``Node`` the
    moment they are read, so a slow page never delays a timestamp; what they
    finish or change then goes to ``publish`` (``Engine._keyups_done``) in
    order, on a task of its own. With ``after_poll``, a host logs in only
    once a poll of one of its nodes has come back online since its last
    session, so the poll's own login always comes first (an Asterisk with
    ``allowmultiplelogin = no`` then refuses the listener, not the poll).
    After a failure a host is tried again ``retry_after`` seconds later, and
    its failure and recovery are logged once each.
    """

    def __init__(
        self,
        events: KeyEvents,
        hosts: list[tuple[dict[str, Any], list[str]]],
        publish: Publish,
        connect: Callable[[dict[str, Any], list[str]], Awaitable[EventSession]] | None = None,
        retry_after: float = RETRY_AFTER,
        after_poll: bool = False,
        idle_ping: float = IDLE_PING,
    ) -> None:
        self.events = events
        self.hosts = hosts
        self.publish = publish
        self.connect = connect or (lambda login, nodes: connect_ami(login))
        self.retry_after = retry_after
        self.after_poll = after_poll
        self.idle_ping = idle_ping
        self._tasks: list[asyncio.Task] = []
        self._timer: asyncio.TimerHandle | None = None
        self._failing: set[tuple[Any, ...]] = set()
        self._out: asyncio.Queue[tuple[list[Keyup], bool, float]] | None = None

    def start(self) -> None:
        """Open the sessions; no hosts, no sessions."""
        if not self.hosts:
            return
        self._out = asyncio.Queue()
        self._spawn(self._publisher(), "key events publish")
        for login, nodes in self.hosts:
            self._spawn(self._run(login, nodes), f"key events {','.join(nodes)}")

    async def close(self) -> None:
        """Stop the sessions and the debounce timer."""
        if self._timer is not None:
            self._timer.cancel()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        self._out = None

    # Handlers for each input, with the time it arrived; they wait for the publish (tests, and the engine).

    async def up(self, nodes: list[str], now: float) -> None:
        """A session for ``nodes`` logged in at ``now``."""
        await self.publish(self.events.up(nodes, now), False, now)

    async def down(self, nodes: list[str], now: float) -> None:
        """The session for ``nodes`` failed at ``now``; store what that ended."""
        finished = self.events.down(nodes, now)
        await self.publish(finished, bool(finished), now)

    async def receive(self, fields: dict[str, str], now: float) -> None:
        """One event's fields (``parse_message``), as it arrived at ``now``."""
        await self.publish(*self.events.event(fields, now), now)

    async def settle(self, now: float) -> None:
        """Store the key-ups whose debounce has run out by ``now``."""
        finished = self.events.settle(now)
        await self.publish(finished, bool(finished), now)

    # The sessions: apply at once, publish later in order.

    def _emit(self, finished: list[Keyup], changed: bool, now: float) -> None:
        self._arm()
        if self._out is not None and (finished or changed):
            self._out.put_nowait((finished, changed or bool(finished), now))

    async def _publisher(self) -> None:
        assert self._out is not None
        while True:
            finished, changed, now = await self._out.get()
            try:
                await self.publish(finished, changed, now)
            except Exception:
                log.exception("key events: could not store or publish key-ups")

    def _spawn(self, work: Awaitable[None], name: str) -> None:
        task = asyncio.ensure_future(work)
        task.set_name(name)
        task.add_done_callback(self._stopped)
        self._tasks.append(task)

    @staticmethod
    def _stopped(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            log.error("key events: %s stopped", task.get_name(), exc_info=task.exception())

    def _arm(self) -> None:
        """Settle once the earliest waiting 0 has had its DEBOUNCE, so ends never wait for a poll."""
        due = self.events.pending()
        if due is None or self._timer is not None:
            return
        loop = asyncio.get_running_loop()

        def fire() -> None:
            self._timer = None
            now = time.time()
            self._emit(self.events.settle(now), False, now)

        self._timer = loop.call_later(max(0.0, due + DEBOUNCE - time.time()) + 0.01, fire)

    async def _run(self, login: dict[str, Any], nodes: list[str]) -> None:
        key = AmiPool.key(login) if login.get("host") else tuple(nodes)
        while True:
            while self.after_poll and not self.events.online & set(nodes):
                await asyncio.sleep(1.0)
            try:
                session = await self.connect(login, nodes)
            except Exception as exc:
                self._failed(key, nodes, exc)
                await asyncio.sleep(self.retry_after)
                continue
            if key in self._failing:
                self._failing.discard(key)
                log.info("key events: session for %s is up again", ", ".join(nodes))
            self._emit(self.events.up(nodes, time.time()), False, time.time())
            try:
                await self._listen(session)
            except Exception as exc:
                self._failed(key, nodes, exc)
            finally:
                session.close()
                now = time.time()
                finished = self.events.down(nodes, now)
                self._emit(finished, bool(finished), now)
            await asyncio.sleep(self.retry_after)

    async def _listen(self, session: EventSession) -> None:
        pinged = False
        while True:
            try:
                raw = await session.read(self.idle_ping)
            except TimeoutError:
                if pinged:
                    raise AmiError("no answer to a ping") from None
                await session.ping()
                pinged = True
                continue
            now = time.time()
            pinged = False
            fields = parse_message(raw)
            if fields.get("event"):
                self._emit(*self.events.event(fields, now), now)

    def _failed(self, key: tuple[Any, ...], nodes: list[str], exc: BaseException) -> None:
        if key in self._failing:
            return
        self._failing.add(key)
        log.warning("key events: no session for %s (%s); counting their key-ups from polls, retrying every %.0f s",
                    ", ".join(nodes), exc, self.retry_after)


def event_hosts(settings: Settings, repeaters: Iterable[str]) -> list[tuple[dict[str, Any], list[str]]]:
    """Each AMI login serving a repeater with key events on, with those repeaters, in config order.

    The demo has no logins; each of its repeaters gets a session of its own.
    """
    hosts: dict[Any, tuple[dict[str, Any], list[str]]] = {}
    for node in settings.monitored_ids():
        if node not in repeaters or not settings.node_info(node).key_events:
            continue
        cfg = settings.node_by_id(node)
        if cfg is None:
            continue
        login = {} if settings.demo else cfg.ami()
        key = ("demo", node) if settings.demo else AmiPool.key(login)
        hosts.setdefault(key, (login, []))[1].append(node)
    return list(hosts.values())
