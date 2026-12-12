"""import-archive (fork feature): app_rpt's activity logs into the dashboard's stores.

With ``archivedir`` set in ``rpt.conf``, app_rpt writes one file per node per day,
``<dir>/<node>/YYYYMMDD.txt``, with lines ``YYYYMMDDHHMMSS,EVENT[,value]`` in the
node's local time, whole seconds. ``python3 -m smelite import-archive <dir>``
reads them into the stores for the days before the dashboard kept records of its
own, with the service stopped.

The pieces, each meant to be reused by later payloads:

- ``read_archive``: every line as an ``Event``, in order per node folder. Broken
  lines, and events no payload reads, are counted in the ``Report``.
- ``NumberMap``: old node numbers to new ones by date range (``--map``), for any
  number in the logs (a folder, or a link's far end).
- ``Cutoff``: only days before a store's first record for that node, never today
  (the service recounts today from Last heard at startup).
- ``lock_stores``: the service holds the data folder shared; the import takes it alone.
- ``read_links``: each node folder's links (LINK in, LINKTRX/LINKMONITOR out, to
  LINKDISC or a STARTUP) and the key-ups heard from them.
- Payloads (``PAYLOADS``): each makes a ``Plan`` from the events (what it would
  write, as report lines) whose ``apply`` writes it in one go. A dry run prints the
  plans and applies none. The daily totals, connection history (with its counts by
  class in the totals; only with ``[sessions] enabled = yes``) and Last heard.

``--rename OLD=NEW`` runs on its own, without logs: it moves a renumbered node's
history in the stores (``plan_rename``) to its new number.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import logging
import os
import pwd
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from . import access, demo_network
from .ami import AmiError, AmiPool
from .astdb import NodeDirectory
from .commands import NODE_RE
from .config import Settings, load_settings
from .history import LOCAL, LOCAL_DESC, HistoryStore, Keyup
from .link_class import ClassRule
from .network import NetworkTracker, is_kerchunk
from .parser import describe_node
from .sessions import CLASS_METRICS, CLASSES, SessionStore, kept_on, parse_allowlist
from .totals import LONGEST, PEAKS, TotalsStore, day_of, zone

log = logging.getLogger(__name__)

COMMAND = "import-archive"
# The stores' files in the data folder, named as the service opens them.
HISTORY_DB, TOTALS_DB, SESSIONS_DB = "history.db", "totals.db", "sessions.db"
# The events the payloads read. Anything else app_rpt logs (DTMF, TELEMETRY, CONNECT, ...) is counted and skipped.
EVENTS = frozenset({
    "RXKEY", "RXUNKEY", "TXKEY", "TXUNKEY",
    "LINK", "LINKTRX", "LINKMONITOR", "LINKLOCALMONITOR", "LINKDISC", "LINKFAIL",
    "STARTUP",
})
# app_rpt's own receiver, as the value of RXKEY/RXUNKEY; any other value is a link's far end.
MAIN = "MAIN"
LINE_RE = re.compile(r"^(\d{14}),([A-Z_]+)(?:\(([A-Z])\))?(?:,(.*))?$")
FILE_RE = re.compile(r"^(\d{8})\.txt$")


class StoresLocked(Exception):
    """Another process holds the data folder (the service, or another import)."""


# Store lock


def lock_stores(data_dir: Path, alone: bool) -> int:
    """Lock the data folder, shared (the service) or alone (an import); the open descriptor holds it.

    A ``flock`` on the folder itself, so no lock file can be left owned by the wrong user.
    """
    fd = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if alone else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise StoresLocked(f"{data_dir} is in use") from None
    return fd


def hold_for_service(data_dir: Path) -> int | None:
    """The service's shared hold on the data folder, waiting while an import writes to it.

    A folder that can't be locked never stops the service: it runs unheld (None), as before.
    """
    try:
        try:
            return lock_stores(data_dir, alone=False)
        except StoresLocked:
            log.warning("an import is writing to %s; waiting for it to finish", data_dir)
        fd = os.open(data_dir, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(fd, fcntl.LOCK_SH)
        return fd
    except OSError as exc:
        log.warning("could not hold %s against imports: %s", data_dir, exc.strerror or exc)
        return None


# Reading the logs


@dataclass(frozen=True)
class Event:
    """One log line. ``folder`` is the node folder it came from, before any number map."""

    folder: str
    when: float
    name: str
    value: str = ""
    # app_rpt's suffix on some names: LINK(P) a phone-mode link, RXUNKEY(T) a link's key-up timed out.
    flag: str = ""


@dataclass
class Report:
    """What was read, and what was skipped."""

    root: Path
    files: int = 0
    lines: int = 0
    broken: int = 0
    ignored: Counter = field(default_factory=Counter)
    first_day: str = ""
    last_day: str = ""

    def summary(self) -> list[str]:
        span = f" ({self.first_day} to {self.last_day})" if self.first_day else ""
        found = [f"Read {plural(self.files, 'file')}, {plural(self.lines, 'line')} from {self.root}{span}."]
        if self.broken:
            found.append(f"Skipped {plural(self.broken, 'broken line')}.")
        if self.ignored:
            names = ", ".join(f"{name} {count}" for name, count in sorted(self.ignored.items()))
            found.append(f"Skipped {plural(sum(self.ignored.values()), 'line')} of events not imported ({names}).")
        return found


def parse_line(line: str, tz: tzinfo | None) -> tuple[float, str, str, str] | None:
    """``(when, name, flag, value)`` from one log line, or None when it can't be read."""
    match = LINE_RE.match(line.strip())
    if match is None:
        return None
    stamp, name, flag, value = match.groups()
    try:
        when = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=tz).timestamp()
    except ValueError:
        return None
    return when, name, flag or "", value or ""


def read_archive(root: Path, tz: tzinfo | None) -> tuple[list[Event], Report]:
    """Every event under ``root``, node folder by node folder, each folder's files in date order.

    Files other than ``YYYYMMDD.txt`` (app_rpt's audio recordings share the folders) are passed over.
    """
    report = Report(root)
    events: list[Event] = []
    days: list[str] = []
    for folder in sorted(path for path in root.iterdir() if path.is_dir() and NODE_RE.match(path.name)):
        files = sorted(path for path in folder.iterdir() if path.is_file() and FILE_RE.match(path.name))
        for path in files:
            report.files += 1
            days.append(path.name[:8])
            with path.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    report.lines += 1
                    parsed = parse_line(line, tz)
                    if parsed is None:
                        report.broken += 1
                        continue
                    when, name, flag, value = parsed
                    if name not in EVENTS:
                        report.ignored[name] += 1
                        continue
                    events.append(Event(folder.name, when, name, value, flag))
    if days:
        report.first_day, report.last_day = (f"{day[:4]}-{day[4:6]}-{day[6:]}" for day in (min(days), max(days)))
    return events, report


# Number map


@dataclass(frozen=True)
class Renumber:
    """``old`` was ``new``'s number from ``first`` to ``last`` (ISO days, inclusive; blank: open-ended)."""

    old: str
    new: str
    first: str = ""
    last: str = ""

    def covers(self, day: str) -> bool:
        return (not self.first or day >= self.first) and (not self.last or day <= self.last)


def parse_renumber(text: str) -> Renumber:
    """``OLD=NEW`` or ``OLD=NEW,FROM..TO``, either end of the range left blank for open-ended."""
    numbers, _comma, span = text.partition(",")
    old, equals, new = (part.strip() for part in numbers.partition("="))
    if not equals or not NODE_RE.match(old) or not NODE_RE.match(new) or old == new:
        raise argparse.ArgumentTypeError(f"{text!r}: expected OLD=NEW or OLD=NEW,FROM..TO with two node numbers")
    first = last = ""
    if span:
        low, dots, high = (part.strip() for part in span.partition(".."))
        try:
            first = date.fromisoformat(low).isoformat() if low else ""
            last = date.fromisoformat(high).isoformat() if high else ""
        except ValueError:
            dots = ""
        if not dots or (first and last and last < first):
            raise argparse.ArgumentTypeError(f"{text!r}: expected a range of days like 2026-12-01..2026-12-06")
    return Renumber(old, new, first, last)


class NumberMap:
    """Old node numbers to new ones by day. Rules don't chain: each number is mapped once."""

    def __init__(self, rules: Sequence[Renumber] = ()):
        self.rules = list(rules)
        for index, rule in enumerate(self.rules):
            for other in self.rules[:index]:
                if other.old == rule.old and _overlap(other, rule):
                    raise ValueError(f"--map {rule.old} has overlapping date ranges")

    def resolve(self, node: str, day: str) -> str:
        """The number ``node`` stands for on ``day``."""
        for rule in self.rules:
            if rule.old == node and rule.covers(day):
                return rule.new
        return node


def _overlap(one: Renumber, two: Renumber) -> bool:
    return (not one.first or not two.last or one.first <= two.last) and (not two.first or not one.last or two.first <= one.last)


# Days to fill


@dataclass(frozen=True)
class Cutoff:
    """The days a store may be filled for each node: before its first record there, and before today."""

    first: Mapping[str, str]
    today: str

    def allows(self, node: str, day: str) -> bool:
        return day < self.today and day < self.first.get(node, self.today)


# Payloads


@dataclass
class Context:
    """What every payload needs: the site, the zone days run in, the number map and today.

    With connection history on, also today's allowlists (``read_allowlists``): ``members``, the
    nodes they were read from, and a line for each that couldn't be read.
    """

    settings: Settings
    tz: tzinfo | None
    numbers: NumberMap
    today: str
    members: frozenset[str] = frozenset()
    allowlists: Sequence[str] = ()
    unread: Sequence[str] = ()

    def day(self, when: float) -> str:
        return day_of(when, self.tz)


class Plan(Protocol):
    def lines(self) -> list[str]: ...

    def apply(self) -> None: ...


@dataclass
class KeyupCounts:
    """Key-ups that couldn't be paired, and so aren't counted."""

    restarted: int = 0
    unfinished: int = 0
    rekeyed: int = 0
    unkeyed: int = 0

    def lines(self) -> list[str]:
        parts = [
            (self.restarted, "key-up", "cut off by a restart (STARTUP)"),
            (self.unfinished, "key-up", "still open where the logs end"),
            (self.rekeyed, "key-up", "repeated before an unkey"),
            (self.unkeyed, "unkey", "with no key-up"),
        ]
        found = ", ".join(f"{plural(count, word)} {what}" for count, word, what in parts if count)
        return [f"  Not counted: {found}."] if found else []


def local_keyups(events: Iterable[Event], counts: KeyupCounts) -> Iterator[Keyup]:
    """Each node folder's own receiver key-ups (RXKEY,MAIN to RXUNKEY,MAIN), on the folder's number.

    A STARTUP ends an open key-up, but leaves no time for its end, so that key-up isn't counted.
    A second RXKEY while keyed keeps the first.
    """
    open_: dict[str, Event] = {}
    for event in events:
        if event.name == "STARTUP":
            if open_.pop(event.folder, None) is not None:
                counts.restarted += 1
        elif event.name == "RXKEY" and event.value == MAIN:
            if event.folder in open_:
                counts.rekeyed += 1
            else:
                open_[event.folder] = event
        elif event.name == "RXUNKEY" and event.value == MAIN:
            began = open_.pop(event.folder, None)
            if began is None:
                counts.unkeyed += 1
                continue
            yield Keyup(node=event.folder, source=LOCAL, desc=LOCAL_DESC, started=began.when,
                        ended=max(began.when, event.when))
    counts.unfinished += len(open_)


def plural(count: int, word: str) -> str:
    """``1 day``, ``2 days``."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _seconds(value: float) -> str:
    whole = int(round(value))
    return f"{whole // 3600}:{whole // 60 % 60:02d}:{whole % 60:02d}"


@dataclass
class TotalsPlan:
    """Daily totals to add: each node's own key-ups, kerchunks and talk time by day."""

    path: Path
    amounts: dict[tuple[str, str, str], float]
    first: Mapping[str, str]
    held: dict[str, int]
    unwatched: Counter
    counts: KeyupCounts

    def lines(self) -> list[str]:
        found = ["Daily totals:"]
        nodes = sorted({node for _day, node, _metric in self.amounts} | set(self.held))
        for node in nodes:
            days = sorted({day for day, owner, _metric in self.amounts if owner == node})
            total = Counter()
            for (_day, owner, metric), value in self.amounts.items():
                if owner == node:
                    total[metric] += value
            if days:
                found.append(
                    f"  {node}: {days[0]} to {days[-1]} ({plural(len(days), 'day')}):"
                    f" {plural(int(total['keyups']), 'key-up')} ({plural(int(total['kerchunks']), 'kerchunk')}),"
                    f" {_seconds(total['talk_seconds'])} talk"
                )
            if self.held.get(node):
                since = f" ({self.first[node]})" if node in self.first else ""
                found.append(f"  {node}: {plural(self.held[node], 'day')} left alone: on or after its first record{since},"
                             " or today")
        if not nodes:
            found.append("  Nothing to add.")
        if self.unwatched:
            names = ", ".join(f"{node} ({plural(count, 'key-up')})" for node, count in sorted(self.unwatched.items()))
            found.append(f"  Not on this dashboard, so left out: {names}.")
        return found + self.counts.lines()

    def apply(self) -> None:
        if not self.amounts:
            return
        store = TotalsStore(self.path)
        try:
            store.add(self.amounts)
        finally:
            store.close()


# The daily totals the import fills.
TOTALS_METRICS = ("keyups", "kerchunks", "talk_seconds")


def totals_first_days(path: Path) -> dict[str, str]:
    """Each node's first day with the metrics the import fills, in the file at ``path`` (never created).

    Only those: a link up for days when the service started counts its session on the day it connected,
    which would hold back days the service never counted key-ups for.
    """
    if not path.exists():
        return {}
    store = TotalsStore(path)
    try:
        return store.first_days(TOTALS_METRICS)
    finally:
        store.close()


def plan_totals(context: Context, events: Sequence[Event]) -> TotalsPlan:
    """Count each node's own key-ups by day, with the live kerchunk rule (only repeaters' with roles)."""
    settings = context.settings
    path = settings.data_dir / TOTALS_DB
    network = NetworkTracker({node: settings.node_info(node) for node in settings.monitored_ids()})
    repeaters = list(network.repeaters) if network.active else None
    watched = set(settings.monitored_ids())
    first = totals_first_days(path)
    cutoff = Cutoff(first, context.today)
    counts = KeyupCounts()
    amounts: dict[tuple[str, str, str], float] = defaultdict(float)
    held: dict[str, set[str]] = defaultdict(set)
    unwatched: Counter = Counter()
    for keyup in local_keyups(events, counts):
        day = context.day(keyup.started)
        node = context.numbers.resolve(keyup.node, day)
        if node not in watched:
            unwatched[node] += 1
            continue
        if not cutoff.allows(node, day):
            held[node].add(day)
            continue
        row = {**keyup.as_dict(), "node": node}
        amounts[(day, node, "keyups")] += 1
        amounts[(day, node, "talk_seconds")] += row["seconds"]
        if is_kerchunk(row, settings.kerchunk_seconds, repeaters):
            amounts[(day, node, "kerchunks")] += 1
    return TotalsPlan(path, dict(amounts), first, {node: len(days) for node, days in held.items()}, unwatched, counts)


# Links and link key-ups: connection history and Last heard


# app_rpt logs LINK when a call comes in to the node, and LINKTRX, LINKMONITOR or LINKLOCALMONITOR when a
# call it placed is answered: the direction, as app_rpt reports it for a live link.
OPENED = {"LINK": "IN", "LINKTRX": "OUT", "LINKMONITOR": "OUT", "LINKLOCALMONITOR": "OUT"}
# LINKDISC ends a link that connected; LINKFAIL one that never did.
ENDED = ("LINKDISC", "LINKFAIL")


@dataclass
class Span:
    """One link on a node folder, from its logged connect to its end, with the far end as logged."""

    folder: str
    remote: str
    direction: str
    connected: float
    ended: float = 0.0
    keyups: list[Keyup] = field(default_factory=list)


@dataclass
class LinkCounts:
    """Links that aren't sessions, and links ended by a restart."""

    failed: int = 0
    unopened: int = 0
    unfinished: int = 0
    restarted: int = 0

    def lines(self) -> list[str]:
        parts = [
            (self.failed, "link", "that never connected (LINKFAIL)"),
            (self.unopened, "disconnect", "with no connect logged before it"),
            (self.unfinished, "link", "still up where the logs end"),
        ]
        found = ", ".join(f"{plural(count, word)} {what}" for count, word, what in parts if count)
        lines = [f"  Not imported: {found}." if found else ""]
        if self.restarted:
            lines.append(f"  {plural(self.restarted, 'link')} still up at a restart (STARTUP): each ends at the"
                         " restart.")
        return [line for line in lines if line]


def read_links(
    events: Iterable[Event], links: LinkCounts, counts: KeyupCounts,
) -> tuple[list[Span], list[tuple[Keyup, Span | None]]]:
    """Each node folder's links, and its key-ups from links (RXKEY,<far end> to RXUNKEY), on the folder's number.

    A link's key-ups are on its span too. A STARTUP ends the folder's open links at the
    restart (app_rpt logs no disconnect when Asterisk stops) and drops its open key-ups, which
    have no logged end. A key-up still open when its link ends ends with it. A second connect
    while a link is up (app_rpt replacing an incoming link) keeps the first.
    """
    spans: list[Span] = []
    heard: list[tuple[Keyup, Span | None]] = []
    up: dict[tuple[str, str], Span] = {}
    keyed: dict[tuple[str, str], tuple[Event, Span | None]] = {}

    def unkey(began: tuple[Event, Span | None], when: float) -> None:
        event, span = began
        keyup = Keyup(node=event.folder, source=event.value, desc="", started=event.when, ended=max(event.when, when))
        if span is not None:
            span.keyups.append(keyup)
        heard.append((keyup, span))

    for event in events:
        key = (event.folder, event.value)
        if event.name == "STARTUP":
            for open_key in [open_key for open_key in keyed if open_key[0] == event.folder]:
                del keyed[open_key]
                counts.restarted += 1
            for open_key in [open_key for open_key in up if open_key[0] == event.folder]:
                span = up.pop(open_key)
                span.ended = max(span.connected, event.when)
                spans.append(span)
                links.restarted += 1
        elif event.name in OPENED and event.value:
            up.setdefault(key, Span(event.folder, event.value, OPENED[event.name], event.when))
        elif event.name in ENDED:
            began = keyed.pop(key, None)
            if began is not None:
                unkey(began, event.when)
            span = up.pop(key, None)
            if span is None:
                if event.name == "LINKFAIL":
                    links.failed += 1
                else:
                    links.unopened += 1
                continue
            span.ended = max(span.connected, event.when)
            spans.append(span)
        elif event.name == "RXKEY" and event.value and event.value != MAIN:
            if key in keyed:
                counts.rekeyed += 1
            else:
                keyed[key] = (event, up.get(key))
        elif event.name == "RXUNKEY" and event.value and event.value != MAIN:
            began = keyed.pop(key, None)
            if began is None:
                counts.unkeyed += 1
            else:
                unkey(began, event.when)
    links.unfinished += len(up)
    counts.unfinished += len(keyed)
    return spans, heard


def first_days(path: Path, table: str, column: str, tz: tzinfo | None) -> dict[str, str]:
    """Each node's first record in a store: the day (in ``tz``) of its earliest ``column``. Never creates the file."""
    if not path.is_file():
        return {}
    db = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is None:
            return {}
        rows = db.execute(f"SELECT node, MIN({column}) FROM {table} GROUP BY node")
        return {node: day_of(first, tz) for node, first in rows if first is not None}
    finally:
        db.close()


def describer(settings: Settings) -> Callable[[str], str]:
    """Names for node numbers from the node directory's saved files (never fetched), as the live page names links."""
    directory = NodeDirectory(settings.astdb_file, settings.private_db, "", settings.db_refresh_minutes)
    try:
        directory.load_files()
    except OSError as exc:
        log.warning("could not read the node directory: %s", exc)
    return lambda node: describe_node(node, directory.rows, settings.overrides)


def member_nodes(settings: Settings) -> list[str]:
    """Whose allowlists make a Member, as the live dashboard reads them: the hubs', or with no hubs every node's.

    Never a partner's (a hub or repeater with an operator tag).
    """
    infos = {node: settings.node_info(node) for node in settings.monitored_ids()}
    partners = {node for node, info in infos.items() if info.role in ("hub", "repeater") and info.operator}
    hubs = [node for node, info in infos.items() if info.role == "hub"]
    return [node for node in hubs or infos if node not in partners]


def read_allowlists(settings: Settings, nodes: Sequence[str]) -> tuple[set[str], list[str]]:
    """Today's allowlist entries (upper case) of ``nodes`` over AMI, and a line for each node that couldn't be read.

    Asterisk keeps running while the service is stopped, so the lists are there to read.
    """
    if settings.demo:
        return {entry.upper() for node in nodes for entry in demo_network.ALLOWLIST.get(node, ())}, []
    return asyncio.run(_read_allowlists(settings, nodes))


async def _read_allowlists(settings: Settings, nodes: Sequence[str]) -> tuple[set[str], list[str]]:
    pool = AmiPool()
    members: set[str] = set()
    unread: list[str] = []
    try:
        for node in nodes:
            command = access.show_command("allow", node)
            try:
                raw = await pool.call(settings.node_by_id(node).ami(), lambda client: client.command(command))
            except AmiError as exc:
                unread.append(f"{node} ({exc})")
                continue
            if "response: error" in raw.lower():
                unread.append(f"{node} (refused)")
                continue
            members |= parse_allowlist(raw, node)
    finally:
        await pool.close()
    return members, unread


def _span_days(days: Iterable[str]) -> str:
    days = sorted(set(days))
    return f"{days[0]} to {days[-1]} ({plural(len(days), 'day')})"


def _held_lines(held: Mapping[str, int], first: Mapping[str, str], what: str) -> list[str]:
    found = []
    for node, count in sorted(held.items()):
        since = f" ({first[node]})" if node in first else ""
        found.append(f"  {node}: {plural(count, what)} left alone: on or after its first record{since}, or today.")
    return found


def _unwatched_lines(unwatched: Counter, what: str) -> list[str]:
    if not unwatched:
        return []
    names = ", ".join(f"{node} ({plural(count, what)})" for node, count in sorted(unwatched.items()))
    return [f"  Not on this dashboard, so left out: {names}."]


@dataclass
class SessionsPlan:
    """Connection-history sessions to add, and their counts by class in the daily totals."""

    settings: Settings
    tz: tzinfo | None
    rows: list[dict] = field(default_factory=list)
    amounts: dict[tuple[str, str, str], float] = field(default_factory=dict)
    first: Mapping[str, str] = field(default_factory=dict)
    held: Counter = field(default_factory=Counter)
    unwatched: Counter = field(default_factory=Counter)
    old: int = 0
    links: LinkCounts = field(default_factory=LinkCounts)
    allowlists: Sequence[str] = ()
    members: int = 0
    unread: Sequence[str] = ()

    def lines(self) -> list[str]:
        found = ["Connection history:"]
        if not self.settings.sessions_enabled:
            return found + ["  Off ([sessions] enabled = no), so no sessions imported."]
        nodes = sorted({row["node"] for row in self.rows})
        for node in nodes:
            mine = [row for row in self.rows if row["node"] == node]
            classes = Counter(row["class"] for row in mine)
            by_class = ", ".join(f"{classes[name]} {name}" for name in CLASSES if classes[name])
            days = (day_of(row["connected"], self.tz) for row in mine)
            found.append(f"  {node}: {_span_days(days)}: {plural(len(mine), 'session')} ({by_class})")
        found += _held_lines(self.held, self.first, "session")
        if not nodes and not self.held:
            found.append("  Nothing to add.")
        found += _unwatched_lines(self.unwatched, "session")
        if self.old:
            found.append(f"  {plural(self.old, 'session')} older than [sessions] keep_days"
                         f" ({self.settings.sessions_days}), which the service would remove at once, left out.")
        if self.allowlists:
            found.append(f"  Members: by today's allowlists of {', '.join(self.allowlists)}"
                         f" ({self.members} {'entry' if self.members == 1 else 'entries'}), not those of the days"
                         " imported.")
        for line in self.unread:
            found.append(f"  Could not read the allowlist of {line}: nobody on it is a Member.")
        return found + self.links.lines()

    def apply(self) -> None:
        if not self.rows:
            return
        sessions = SessionStore(self.settings.data_dir / SESSIONS_DB, self.settings.sessions_days)
        try:
            sessions.add_ended(self.rows)
        finally:
            sessions.close()
        totals = TotalsStore(self.settings.data_dir / TOTALS_DB)
        try:
            totals.add(self.amounts)
        finally:
            totals.close()


def plan_sessions(context: Context, events: Sequence[Event]) -> SessionsPlan:
    """Each link a session, kept once (on the hub end), classed by the live rule, and counted by class in the totals.

    Only with connection history on, which stores who links in.
    """
    settings = context.settings
    plan = SessionsPlan(settings, context.tz, allowlists=context.allowlists, members=len(context.members),
                        unread=context.unread)
    if not settings.sessions_enabled:
        return plan
    watched = settings.display_order()
    monitored = set(settings.monitored_ids())
    hubs = [node for node in watched if settings.node_info(node).role == "hub"]
    rule = ClassRule.for_site(settings, context.members)
    describe = describer(settings)
    plan.first = first_days(settings.data_dir / SESSIONS_DB, "sessions", "connected", context.tz)
    cutoff = Cutoff(plan.first, context.today)
    oldest = time.time() - settings.sessions_days * 86400
    spans, _heard = read_links(events, plan.links, KeyupCounts())
    amounts: dict[tuple[str, str, str], float] = defaultdict(float)
    for span in spans:
        day = context.day(span.connected)
        node = context.numbers.resolve(span.folder, day)
        remote = context.numbers.resolve(span.remote, day)
        if node not in monitored:
            plan.unwatched[node] += 1
            continue
        if not kept_on(node, remote, watched, hubs):
            continue
        if not cutoff.allows(node, day):
            plan.held[node] += 1
            continue
        if span.ended < oldest:
            plan.old += 1
            continue
        cls = rule.classify(node, remote, span.direction)
        plan.rows.append({
            "node": node, "remote": remote, "desc": describe(remote), "class": cls, "direction": span.direction,
            "connected": span.connected, "disconnected": span.ended, "keyups": len(span.keyups),
            "talk_seconds": sum(keyup.as_dict()["seconds"] for keyup in span.keyups),
        })
        amounts[(day, node, CLASS_METRICS[cls])] += 1
    plan.amounts = dict(amounts)
    return plan


@dataclass
class HeardPlan:
    """Last heard key-ups to add: each node's own receiver's, and those from its links."""

    settings: Settings
    tz: tzinfo | None
    rows: list[Keyup] = field(default_factory=list)
    first: Mapping[str, str] = field(default_factory=dict)
    held: Counter = field(default_factory=Counter)
    unwatched: Counter = field(default_factory=Counter)
    old: int = 0
    counts: KeyupCounts = field(default_factory=KeyupCounts)

    def lines(self) -> list[str]:
        found = ["Last heard:"]
        if not self.settings.history_enabled:
            return found + ["  Off ([history] enabled = no), so no key-ups imported."]
        nodes = sorted({keyup.node for keyup in self.rows})
        for node in nodes:
            mine = [keyup for keyup in self.rows if keyup.node == node]
            local = sum(1 for keyup in mine if keyup.source == LOCAL)
            parts = [f"{local} from its own receiver" if local else "",
                     f"{len(mine) - local} from links" if len(mine) > local else ""]
            days = (day_of(keyup.started, self.tz) for keyup in mine)
            found.append(f"  {node}: {_span_days(days)}: {plural(len(mine), 'key-up')}"
                         f" ({', '.join(part for part in parts if part)})")
        found += _held_lines(self.held, self.first, "key-up")
        if not nodes and not self.held:
            found.append("  Nothing to add.")
        found += _unwatched_lines(self.unwatched, "key-up")
        if self.old:
            found.append(f"  {plural(self.old, 'key-up')} older than [history] keep_days"
                         f" ({self.settings.history_days}), which the service would remove at once, left out.")
        return found + self.counts.lines()

    def apply(self) -> None:
        if not self.rows:
            return
        history = HistoryStore(self.settings.data_dir / HISTORY_DB, self.settings.history_days)
        try:
            history.add_many(self.rows)
        finally:
            history.close()


def plan_heard(context: Context, events: Sequence[Event]) -> HeardPlan:
    """Last heard as the live dashboard records it: every node's own key-ups and its links' key-ups.

    With roles, a link's key-up carries the link's class, as live ones do. A key-up on a link
    whose connect isn't in the logs gets one only when the class doesn't depend on who dialed.
    """
    settings = context.settings
    plan = HeardPlan(settings, context.tz)
    if not settings.history_enabled:
        return plan
    watched = set(settings.monitored_ids())
    roles = NetworkTracker({node: settings.node_info(node) for node in settings.monitored_ids()}).active
    rule = ClassRule.for_site(settings, context.members)
    describe = describer(settings)
    plan.first = first_days(settings.data_dir / HISTORY_DB, "heard", "started", context.tz)
    cutoff = Cutoff(plan.first, context.today)
    oldest = time.time() - settings.history_days * 86400
    _spans, links = read_links(events, LinkCounts(), plan.counts)
    found = [(keyup, None) for keyup in local_keyups(events, plan.counts)] + links
    for keyup, span in sorted(found, key=lambda pair: pair[0].started):
        day = context.day(keyup.started)
        node = context.numbers.resolve(keyup.node, day)
        if node not in watched:
            plan.unwatched[node] += 1
            continue
        if not cutoff.allows(node, day):
            plan.held[node] += 1
            continue
        if keyup.started < oldest:
            plan.old += 1
            continue
        if keyup.source == LOCAL:
            plan.rows.append(Keyup(node=node, source=LOCAL, desc=LOCAL_DESC, started=keyup.started, ended=keyup.ended))
            continue
        remote = context.numbers.resolve(keyup.source, day)
        cls = ""
        if roles:
            if span is not None:
                cls = rule.classify(node, remote, span.direction)
            else:
                incoming, outgoing = (rule.classify(node, remote, direction) for direction in ("IN", "OUT"))
                cls = incoming if incoming == outgoing else ""
        plan.rows.append(Keyup(node=node, source=remote, desc=describe(remote), started=keyup.started,
                               ended=keyup.ended, link_class=cls))
    return plan


# Each payload: (context, events) -> Plan.
PAYLOADS: tuple[Callable[[Context, Sequence[Event]], Plan], ...] = (plan_totals, plan_sessions, plan_heard)


# The command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"python3 -m smelite {COMMAND}",
        description="Import app_rpt's activity logs (archivedir) into the dashboard's stores, "
                    "for the days before its own records. Stop the service first.",
    )
    parser.add_argument("archive", type=Path, nargs="?", help="app_rpt's archivedir: <dir>/<node>/YYYYMMDD.txt")
    parser.add_argument("--config", help="path to smelite.ini")
    parser.add_argument(
        "--map", dest="renumber", action="append", default=[], type=parse_renumber, metavar="OLD=NEW[,FROM..TO]",
        help="count a node number's logs under a new number, for the days given (repeatable)",
    )
    parser.add_argument(
        "--timezone", help="the zone the logs' times are in (default: [history] timezone, else the system's)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print what would be imported and write nothing")
    parser.add_argument(
        "--rename", type=parse_rename, metavar="OLD=NEW",
        help="move a renumbered node's history in the stores to its new number (on its own, without a folder)",
    )
    parser.add_argument("--merge", action="store_true",
                        help="with --rename: add the history to the new number's own records, when it has some")
    return parser


def main(argv: Sequence[str], find_config: Callable[[str | None], Path]) -> int:
    """Run ``import-archive``; the exit code (0 done, 1 refused, 2 bad arguments)."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.rename is not None and (args.archive is not None or args.renumber):
        parser.error("--rename runs on its own, without a folder or --map")
    if args.rename is None and args.merge:
        parser.error("--merge goes with --rename")
    if args.rename is None and args.archive is None:
        parser.error("give app_rpt's archivedir folder, or --rename OLD=NEW")
    path = find_config(args.config)
    if not path.is_file():
        print(f"config not found: {path}", file=sys.stderr)
        return 2
    try:
        # It makes the data folder, which can fail (no permission, a file in the way).
        settings = load_settings(path)
    except OSError as exc:
        print(f"could not load the settings: {exc}", file=sys.stderr)
        return 1
    try:
        days_zone = zone(settings.timezone)
        log_zone = zone(args.timezone) if args.timezone is not None else days_zone
        numbers = NumberMap(args.renumber)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.archive is not None and not args.archive.is_dir():
        print(f"not a folder: {args.archive}", file=sys.stderr)
        return 2
    try:
        owner = settings.data_dir.stat().st_uid
    except OSError as exc:
        print(f"could not read the data folder {settings.data_dir}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    if owner != os.geteuid():
        name = _user(owner)
        print(f"{settings.data_dir} belongs to {name}; run the import as that user (sudo -u {name} ...)", file=sys.stderr)
        return 1
    try:
        # A dry run only reads, so it may run beside the service; it still waits for no import.
        held = lock_stores(settings.data_dir, alone=not args.dry_run)
    except StoresLocked:
        print(f"the stores in {settings.data_dir} are in use: stop the service (or the other import) first",
              file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"could not lock {settings.data_dir}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    try:
        if args.rename is not None:
            try:
                return run_rename(plan_rename(settings, args.rename, args.merge), args.dry_run)
            except sqlite3.Error as exc:
                print(f"could not rename in the stores: {exc}", file=sys.stderr)
                return 1
        context = Context(settings, days_zone, numbers, day_of(time.time(), days_zone))
        if settings.sessions_enabled:
            # The live dashboard reads them only with connection history on, and so does the import.
            nodes = member_nodes(settings)
            members, unread = read_allowlists(settings, nodes) if nodes else (set(), [])
            context.members, context.allowlists, context.unread = frozenset(members), nodes, unread
        try:
            events, report = read_archive(args.archive, log_zone)
        except OSError as exc:
            print(f"could not read the logs: {exc}", file=sys.stderr)
            return 1
        plans = [payload(context, events) for payload in PAYLOADS]
        print("\n".join(report.summary()))
        for plan in plans:
            print("\n".join(plan.lines()))
        if args.dry_run:
            print("Dry run: nothing written.")
            return 0
        for plan in plans:
            plan.apply()
        print("Imported.")
        return 0
    finally:
        os.close(held)


def _user(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


# Renaming a node


def parse_rename(text: str) -> Renumber:
    """``OLD=NEW``: a rename moves every day, so it takes no range."""
    if "," in text:
        raise argparse.ArgumentTypeError(f"{text!r}: expected OLD=NEW with two node numbers (a rename takes no days)")
    return parse_renumber(text)


@dataclass(frozen=True)
class Renamed:
    """A column of node numbers that a rename moves, and how the report names its rows."""

    file: str
    table: str
    column: str
    store: str
    what: str
    where: str

    def survey(self, db: sqlite3.Connection, table: str, plan: RenamePlan) -> None:
        """Add what the report needs beyond the row counts; most columns need nothing."""

    def move(self, db: sqlite3.Connection, table: str, old: str, new: str) -> None:
        db.execute(f"UPDATE {table} SET {self.column} = ? WHERE {self.column} = ?", (new, old))


@dataclass(frozen=True)
class RenamedDaily(Renamed):
    """Daily totals: the old number's days, added to any the new number has."""

    def survey(self, db: sqlite3.Connection, table: str, plan: RenamePlan) -> None:
        days = {node: {row[0] for row in db.execute(f"SELECT DISTINCT day FROM {table} WHERE {self.column} = ?",
                                                     (node,))}
                for node in (plan.old, plan.new)}
        plan.days = sorted(days[plan.old])
        plan.shared_days = sorted(days[plan.old] & days[plan.new])

    def move(self, db: sqlite3.Connection, table: str, old: str, new: str) -> None:
        _move_daily(db, table, old, new)


@dataclass(frozen=True)
class RenamedSessions(Renamed):
    """Sessions: the old number's links are over, so open ones end where they were last seen."""

    def survey(self, db: sqlite3.Connection, table: str, plan: RenamePlan) -> None:
        plan.still_open += db.execute(f"SELECT COUNT(*) FROM {table} WHERE {self.column} = ? AND disconnected IS NULL",
                                      (plan.old,)).fetchone()[0]

    def move(self, db: sqlite3.Connection, table: str, old: str, new: str) -> None:
        db.execute(f"UPDATE {table} SET disconnected = last_seen WHERE {self.column} = ? AND disconnected IS NULL",
                   (old,))
        super().move(db, table, old, new)


@dataclass(frozen=True)
class RenamedLengths(Renamed):
    """QSO lengths (fork feature: nets): a QSO both numbers hold is one QSO, so a merge keeps one row of it, the longer."""

    def move(self, db: sqlite3.Connection, table: str, old: str, new: str) -> None:
        picked = ", ".join("?" if column == self.column else column for column in ("day", "hub", "opened", "node"))
        db.execute(
            f"INSERT INTO {table} (day, hub, opened, node, seconds) SELECT {picked}, seconds FROM {table}"
            f" WHERE {self.column} = ?"
            " ON CONFLICT (hub, opened, node) DO UPDATE SET seconds = MAX(seconds, excluded.seconds)",
            (new, old),
        )
        db.execute(f"DELETE FROM {table} WHERE {self.column} = ?", (old,))


# Every store of history kept per node number, both ends where a row has two: the node and the far end.
RENAMED = (
    RenamedDaily(TOTALS_DB, "daily", "node", "Daily totals", "value", "on {node}"),
    RenamedLengths(TOTALS_DB, "qso_lengths", "node", "Daily totals", "QSO length", "on {node}"),
    RenamedLengths(TOTALS_DB, "qso_lengths", "hub", "Daily totals", "QSO length",
                   "of QSOs on hub {node}, its repeaters' included"),
    Renamed(HISTORY_DB, "heard", "node", "Last heard", "key-up", "on {node}"),
    Renamed(HISTORY_DB, "heard", "source", "Last heard", "key-up", "from {node} heard on other nodes"),
    RenamedSessions(SESSIONS_DB, "sessions", "node", "Connection history", "session", "on {node}"),
    RenamedSessions(SESSIONS_DB, "sessions", "remote", "Connection history", "session",
                    "of {node} linked into other nodes"),
)
# Per-day highs, not amounts, so a merge keeps the higher of the two.
HIGHEST = PEAKS | LONGEST


@dataclass
class Stores:
    """One connection to the stores in ``RENAMED`` that exist, each attached under its file's stem.

    One connection, so a rename commits across the files at once (no store uses WAL).
    """

    db: sqlite3.Connection
    schemas: dict[str, str]

    def table(self, file: str, table: str) -> str | None:
        """``schema.table``, or None when the file or the table isn't there."""
        schema = self.schemas.get(file)
        if schema is None:
            return None
        found = self.db.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type = 'table' AND name = ?", (table,))
        return f"{schema}.{table}" if found.fetchone() else None

    def count(self, table: str, where: str, *params: str) -> int:
        return self.db.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()[0]


def open_stores(data_dir: Path, readonly: bool) -> Stores | None:
    """The stores in ``RENAMED`` that exist (read only: never created or changed), or None for none."""
    files = list(dict.fromkeys(spec.file for spec in RENAMED if (data_dir / spec.file).is_file()))
    if not files:
        return None

    def name(file: str) -> str:
        path = data_dir / file
        return f"file:{quote(str(path))}?mode=ro" if readonly else str(path)

    db = sqlite3.connect(name(files[0]), uri=readonly)
    try:
        db.execute("PRAGMA busy_timeout = 5000")
        for file in files[1:]:
            db.execute(f"ATTACH DATABASE ? AS {Path(file).stem}", (name(file),))
    except sqlite3.Error:
        db.close()
        raise
    return Stores(db, {files[0]: "main", **{file: Path(file).stem for file in files[1:]}})


@dataclass
class RenamePlan:
    """Rows to move from ``old`` to ``new`` in each store, and what ``new`` already has."""

    data_dir: Path
    old: str
    new: str
    merge: bool
    watched: bool
    moving: dict[Renamed, int] = field(default_factory=dict)
    existing: dict[Renamed, int] = field(default_factory=dict)
    days: list[str] = field(default_factory=list)
    shared_days: list[str] = field(default_factory=list)
    still_open: int = 0

    @property
    def empty(self) -> bool:
        return not any(self.moving.values())

    @property
    def clash(self) -> bool:
        return any(self.existing.values())

    def _counts(self, counts: Mapping[Renamed, int], node: str) -> list[str]:
        found: dict[str, list[str]] = defaultdict(list)
        for spec, count in counts.items():
            if count:
                found[spec.store].append(f"{plural(count, spec.what)} {spec.where.format(node=node)}")
        return [f"{store}: {', '.join(parts)}" for store, parts in found.items()]

    def lines(self) -> list[str]:
        found = [f"Renaming {self.old} to {self.new}:"]
        if self.empty:
            found.append(f"  Nothing to move: no records under {self.old}.")
        for line in self._counts(self.moving, self.old):
            if line.startswith("Daily totals:") and self.days:
                line += f" ({plural(len(self.days), 'day')}, {self.days[0]} to {self.days[-1]};" \
                        " QSOs and sessions by class included)"
            found.append(f"  {line}.")
        if self.still_open:
            found.append(f"  {plural(self.still_open, 'session')} still open under {self.old}: each ends at the last"
                         " poll that saw it.")
        if self.clash and not self.empty:
            found.append(f"  {self.new} already has records:")
            found += [f"    {line}." for line in self._counts(self.existing, self.new)]
            if self.merge:
                if self.shared_days:
                    days = ", ".join(self.shared_days)
                    found.append(f"  Merge: daily totals on {plural(len(self.shared_days), 'day')} both numbers have"
                                 f" ({days}): counts and times added, for the longest QSO and outside talkers"
                                 " the higher kept.")
                found.append(f"  Merge: {self.old}'s key-ups and sessions join {self.new}'s.")
        if not self.watched:
            found.append(f"  {self.new} isn't one of this dashboard's nodes: add it to nodes.ini to see its history.")
        found.append("  Left alone: the action log, scheduled jobs, users' node limits and favorites; change those"
                     " yourself.")
        return found

    def apply(self) -> None:
        if self.empty:
            return
        stores = open_stores(self.data_dir, readonly=False)
        if stores is None:
            return
        db = stores.db
        try:
            with db:
                for spec in RENAMED:
                    table = stores.table(spec.file, spec.table)
                    if table is not None:
                        spec.move(db, table, self.old, self.new)
                airtime = stores.table(TOTALS_DB, "airtime")
                if airtime is not None:
                    # app_rpt's last air-time reading of a number that's gone; the new number's counters are its own.
                    db.execute(f"DELETE FROM {airtime} WHERE node = ?", (self.old,))
        finally:
            db.close()


def _move_daily(db: sqlite3.Connection, table: str, old: str, new: str) -> None:
    """Move ``old``'s daily values to ``new``: added to any it has, or for highs the higher kept."""
    highs = ",".join("?" for _ in HIGHEST) or "''"
    db.execute(
        f"INSERT INTO {table} (day, node, metric, value) SELECT day, ?, metric, value FROM {table} WHERE node = ?"
        " ON CONFLICT (day, node, metric) DO UPDATE SET value ="
        f" CASE WHEN metric IN ({highs}) THEN MAX(value, excluded.value) ELSE value + excluded.value END",
        (new, old, *sorted(HIGHEST)),
    )
    db.execute(f"DELETE FROM {table} WHERE node = ?", (old,))


def plan_rename(settings: Settings, rule: Renumber, merge: bool) -> RenamePlan:
    """Count what a rename would move, reading the stores only (a dry run creates no file)."""
    plan = RenamePlan(settings.data_dir, rule.old, rule.new, merge, rule.new in settings.monitored_ids())
    stores = open_stores(settings.data_dir, readonly=True)
    if stores is None:
        return plan
    try:
        for spec in RENAMED:
            table = stores.table(spec.file, spec.table)
            if table is None:
                continue
            for node, counts in ((rule.old, plan.moving), (rule.new, plan.existing)):
                counts[spec] = stores.count(table, f"{spec.column} = ?", node)
            spec.survey(stores.db, table, plan)
    finally:
        stores.db.close()
    return plan


def run_rename(plan: RenamePlan, dry_run: bool) -> int:
    """Print the plan, then refuse, stop (a dry run) or apply it; the exit code."""
    print("\n".join(plan.lines()))
    if plan.clash and not plan.empty and not plan.merge:
        print(f"{plan.new} already has records: give --merge to add {plan.old}'s history to them", file=sys.stderr)
        return 1
    if dry_run:
        print("Dry run: nothing written.")
        return 0
    plan.apply()
    print("Renamed." if not plan.empty else "Nothing renamed.")
    return 0
