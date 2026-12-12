"""Daily totals (fork feature): counts per node and per hub for each day, never pruned.

Last heard keeps key-ups for ``keep_days``; these totals outlive them. Every
node gets its own receiver's key-ups, kerchunks and talk time, and its
transmitter's on-air time. With node roles, each hub also gets the
transmissions it heard directly, their length, and how many outside nodes
talked, and its QSOs (``qsos.py``), with each repeater counting the QSOs it
took part in. Nets are the QSOs lasting ``net_minutes`` or more: each QSO's
length is kept in ``qso_lengths``, and the counts are split when read, by the
setting at the time, so a change applies to past days too. A key-up belongs
wholly to the day it started; transmitter time is counted as it happens. Days
run midnight to midnight in ``[history] timezone`` (blank: the system's zone).

Transmitter time (air time) is app_rpt's own ``TxTimeToday`` for the nodes in
``air_nodes`` that answer it (``observe_air``), and is measured from polls for
the rest (``observe_tx``). The last reading per node is kept in ``airtime``, so
a restart neither loses nor repeats any.

The ``daily`` table is one row per (day, node, metric), so later features add
metrics (sessions by class) without a schema change.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .airtime import Reading, TxCounters, counted
from .network import ECHO_SLACK, is_kerchunk, transmissions
from .qsos import NET_MINUTES, QSO_QUIET, Lengths, QsoCounter
from .store import SQLiteStore

NODE_METRICS = ("keyups", "kerchunks", "talk_seconds", "tx_seconds")
HUB_METRICS = (
    "transmissions", "transmission_seconds", "outside_talkers",
    # QSOs: the kerchunks among the transmissions (overs are the rest), QSOs and their lengths.
    "transmission_kerchunks", "qsos", "qso_seconds", "qso_longest_seconds",
    # Nets: worked out from qso_lengths as the counts are read, and left out of the QSO figures.
    "nets", "net_seconds",
)
# QSOs and nets a repeater took part in. Only with hubs, so sites without them see no new key.
REPEATER_METRICS = ("qsos", "nets")
# Fork feature (connection history): sessions per class, on the node they're on, by the day they connected.
SESSION_METRICS = ("sessions_club", "sessions_partner", "sessions_linked", "sessions_member", "sessions_visitor")
COUNTS = {"keyups", "kerchunks", "transmissions", "outside_talkers", "transmission_kerchunks", "qsos", "nets", *SESSION_METRICS}
# Distinct per day, so they can't be summed over days; ranges give the busiest day.
PEAKS = {"outside_talkers"}
# The longest of any day, under its own name.
LONGEST = {"qso_longest_seconds"}
PERIODS = ("day", "week", "month", "year")
MAX_RANGE_DAYS = 3660
# The rebuild recomputes the rest from Last heard; transmitter time and session counts live only here.
KEPT_ON_REBUILD = ("tx_seconds", *SESSION_METRICS)
# Polls further apart than this say nothing about the transmitter in between.
TX_GAP = 5.0
# How far before midnight the rebuild reads, so echoes find origins that started just before.
REBUILD_CONTEXT = 300.0


def zone(name: str) -> tzinfo | None:
    """The zone for day boundaries: None (the system's) for a blank name."""
    name = name.strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {name!r}") from exc


def day_of(when: float, tz: tzinfo | None) -> str:
    """The ISO day (YYYY-MM-DD) an instant falls on."""
    return datetime.fromtimestamp(when, tz).date().isoformat()


def day_bounds(day: str, tz: tzinfo | None) -> tuple[float, float]:
    """A day's first instant and the next day's, from the calendar (DST days are 23 or 25 hours)."""
    first = date.fromisoformat(day)
    following = first + timedelta(days=1)

    def midnight(value: date) -> float:
        return datetime(value.year, value.month, value.day, tzinfo=tz).timestamp()

    return midnight(first), midnight(following)


def _value(metric: str, value: float) -> float | int:
    return int(round(value)) if metric in COUNTS else round(value, 1)


_ADD = (
    "INSERT INTO daily (day, node, metric, value) VALUES (?, ?, ?, ?)"
    " ON CONFLICT (day, node, metric) DO UPDATE SET value = value + excluded.value"
)


class DayNets(NamedTuple):
    """One node's nets on one day, from the QSO lengths kept for it."""

    day: str
    node: str
    nets: int
    seconds: float
    # The longest of its other QSOs, None without one.
    longest: float | None


class TotalsStore(SQLiteStore):
    # Backups from before air time have no airtime table; _init adds it after a restore.
    tables = ("daily",)

    def _init(self) -> None:
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS daily (
                day TEXT NOT NULL,
                node TEXT NOT NULL,
                metric TEXT NOT NULL,
                value REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (day, node, metric)
            );
            CREATE TABLE IF NOT EXISTS airtime (
                node TEXT PRIMARY KEY,
                today REAL NOT NULL,
                since_start REAL NOT NULL,
                read_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS qso_lengths (
                day TEXT NOT NULL,
                hub TEXT NOT NULL,
                opened REAL NOT NULL,
                node TEXT NOT NULL,
                seconds REAL NOT NULL,
                PRIMARY KEY (hub, opened, node)
            );
            -- Covers the nets' read (a range of days, grouped by day and node), which logged-out pages make.
            CREATE INDEX IF NOT EXISTS qso_lengths_read ON qso_lengths (day, node, seconds);
            """
        )
        self._db.commit()

    def add(self, amounts: Mapping[tuple[str, str, str], float]) -> None:
        """Add to (day, node, metric) values."""
        self._db.executemany(_ADD, [(*key, amount) for key, amount in amounts.items() if amount])
        self._db.commit()

    def readings(self, nodes: Iterable[str]) -> dict[str, Reading]:
        """The last saved app_rpt reading of each of ``nodes`` that has one."""
        wanted = set(nodes)
        return {
            row["node"]: Reading(TxCounters(row["today"], row["since_start"]), row["read_at"])
            for row in self._db.execute("SELECT node, today, since_start, read_at FROM airtime")
            if row["node"] in wanted
        }

    def save_air(
        self,
        amounts: Mapping[tuple[str, str, str], float],
        readings: Mapping[str, Reading],
        forget: Iterable[str],
    ) -> None:
        """Add air time and save the readings it was counted to, together, so neither is ever saved alone."""
        with self._db:
            self._db.executemany(_ADD, [(*key, amount) for key, amount in amounts.items() if amount])
            self._db.executemany(
                "INSERT OR REPLACE INTO airtime (node, today, since_start, read_at) VALUES (?, ?, ?, ?)",
                [(node, *reading.counters, reading.read_at) for node, reading in readings.items()],
            )
            self._db.executemany("DELETE FROM airtime WHERE node = ?", [(node,) for node in forget])

    def raise_to(self, values: Mapping[tuple[str, str, str], float]) -> None:
        """Set (day, node, metric) values that only grow, keeping a higher stored one."""
        self._db.executemany(
            "INSERT INTO daily (day, node, metric, value) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (day, node, metric) DO UPDATE SET value = MAX(value, excluded.value)",
            [(*key, value) for key, value in values.items()],
        )
        self._db.commit()

    def raise_lengths(self, lengths: Lengths) -> None:
        """Set QSOs' lengths, which only grow, keeping a longer stored one."""
        self._put_lengths(lengths.items())
        self._db.commit()

    def _put_lengths(self, lengths: Iterable[tuple[tuple[str, str, float, str], float]]) -> None:
        self._db.executemany(
            "INSERT INTO qso_lengths (day, hub, opened, node, seconds) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (hub, opened, node) DO UPDATE SET seconds = MAX(seconds, excluded.seconds)",
            [(*key, seconds) for key, seconds in lengths],
        )

    def replace_day(
        self, day: str, values: Mapping[tuple[str, str], float], keep: Sequence[str] = (), lengths: Lengths | None = None,
    ) -> None:
        """Replace one day's values, except the metrics in ``keep``, and its QSOs' lengths."""
        marks = ",".join("?" for _ in keep) or "''"
        with self._db:
            self._db.execute(f"DELETE FROM daily WHERE day = ? AND metric NOT IN ({marks})", (day, *keep))
            self._db.executemany(
                "INSERT INTO daily (day, node, metric, value) VALUES (?, ?, ?, ?)",
                [(day, node, metric, value) for (node, metric), value in values.items() if value and metric not in keep],
            )
            self._db.execute("DELETE FROM qso_lengths WHERE day = ?", (day,))
            self._put_lengths((key, seconds) for key, seconds in (lengths or {}).items() if key[0] == day)

    def qso_lengths(self, first: str, last: str, net_seconds: float) -> list[DayNets]:
        """Per (day, node) with QSO lengths kept, from ``first`` to ``last``: its nets and their total length.

        Nets are the QSOs of ``net_seconds`` or more. One grouped pass over
        ``qso_lengths_read``, which covers it; the rows read are the QSOs kept
        for the days asked, which ``DailyTotals.range`` caps at
        ``MAX_RANGE_DAYS`` and ``today`` at one day.
        """
        rows = self._db.execute(
            "SELECT day, node, SUM(seconds >= :net) AS nets,"
            " SUM(CASE WHEN seconds >= :net THEN seconds ELSE 0 END) AS net_seconds,"
            " MAX(CASE WHEN seconds < :net THEN seconds END) AS longest"
            " FROM qso_lengths WHERE day >= :first AND day <= :last GROUP BY day, node",
            {"net": net_seconds, "first": first, "last": last},
        )
        return [DayNets(row["day"], row["node"], row["nets"], row["net_seconds"], row["longest"]) for row in rows]

    def first_days(self, metrics: Sequence[str]) -> dict[str, str]:
        """Each node's earliest day with a value for any of ``metrics`` (import-archive fills only the days before it)."""
        marks = ",".join("?" for _ in metrics)
        rows = self._db.execute(f"SELECT node, MIN(day) AS first FROM daily WHERE metric IN ({marks}) GROUP BY node",
                                tuple(metrics))
        return {row["node"]: row["first"] for row in rows}

    def rows(self, first: str, last: str) -> list[tuple[str, str, str, float]]:
        """Every (day, node, metric, value) from ``first`` to ``last`` inclusive."""
        return [
            (row["day"], row["node"], row["metric"], row["value"])
            for row in self._db.execute(
                "SELECT day, node, metric, value FROM daily WHERE day >= ? AND day <= ? ORDER BY day", (first, last)
            )
        ]


class DailyTotals:
    """Count finished key-ups and transmissions into ``TotalsStore``, by day.

    ``watched`` is every node we watch, ``hubs`` the ones with ``role = hub``
    (empty without roles, so no hub totals are kept), and ``repeaters`` the
    ones whose key-ups can be kerchunks (None without roles: any node's).
    ``air_nodes`` are the nodes whose TX time is read from app_rpt when they answer.
    """

    def __init__(
        self,
        store: TotalsStore,
        watched: Sequence[str],
        hubs: Sequence[str],
        tz: tzinfo | None,
        kerchunk_seconds: float,
        repeaters: Sequence[str] | None = None,
        air_nodes: Sequence[str] = (),
        qso_quiet: float = QSO_QUIET,
        net_minutes: float = NET_MINUTES,
    ):
        self.store = store
        self.watched = list(watched)
        self.hubs = list(hubs)
        self.tz = tz
        self.kerchunk_seconds = kerchunk_seconds
        self.repeaters = None if repeaters is None else list(repeaters)
        # Outside nodes heard per (day, hub). Only counts are stored, never who talked.
        self._talkers: dict[tuple[str, str], set[str]] = {}
        self._tx_seen: dict[str, tuple[bool, float]] = {}
        self._tx_pending: dict[tuple[str, str, str], float] = defaultdict(float)
        self.air_nodes = set(air_nodes)
        # Each node's last app_rpt reading. Polling measures TX time only for nodes without one;
        # the TX time counted from readings, and the readings changed or forgotten since the
        # last flush, are saved together.
        self._readings: dict[str, Reading] = {}
        self._read_pending: dict[tuple[str, str, str], float] = defaultdict(float)
        self._readings_changed: set[str] = set()
        self._readings_forgotten: set[str] = set()
        self._load_readings()
        self.qso_quiet = qso_quiet
        self.net_minutes = net_minutes
        self.qsos = QsoCounter(self.hubs, self.repeaters or (), qso_quiet, self.day)

    def _load_readings(self) -> None:
        """Take the saved readings as they are, dropping anything not yet saved."""
        self._readings = self.store.readings(self.air_nodes) if self.air_nodes else {}
        self._read_pending = defaultdict(float)
        self._readings_changed, self._readings_forgotten = set(), set()

    def day(self, when: float) -> str:
        """The day (``YYYY-MM-DD`` in the totals' zone) a moment falls on."""
        return day_of(when, self.tz)

    def count(self, finished: Iterable[Mapping[str, Any]], done: Iterable[Mapping[str, Any]]) -> bool:
        """Count key-ups that just ended (``Keyup.as_dict``) and transmissions just finished; True if any counted."""
        done = list(done)
        amounts, talkers = self._tally(finished, done, self._talkers)
        qsos, longest, lengths = self.qsos.add(done)
        for key, amount in qsos.items():
            amounts[key] += amount
        if amounts:
            self.store.add(amounts)
        if lengths:
            self.store.raise_lengths(lengths)
        if talkers or longest:
            # Only recent days' talkers are held, so a day seen afresh never lowers its stored count.
            self.store.raise_to({**talkers, **longest})
        return bool(amounts)

    def _tally(
        self,
        finished: Iterable[Mapping[str, Any]],
        done: Iterable[Mapping[str, Any]],
        seen: dict[tuple[str, str], set[str]],
    ) -> tuple[dict[tuple[str, str, str], float], dict[tuple[str, str, str], float]]:
        """Amounts to add, and outside talker counts per (day, hub) after adding to ``seen``."""
        amounts: dict[tuple[str, str, str], float] = defaultdict(float)
        for row in finished:
            if row.get("kind") != "local":
                continue
            key = (self.day(float(row["started"])), str(row["node"]))
            amounts[(*key, "keyups")] += 1
            amounts[(*key, "talk_seconds")] += float(row.get("seconds") or 0)
            if is_kerchunk(row, self.kerchunk_seconds, self.repeaters):
                amounts[(*key, "kerchunks")] += 1
        talkers: dict[tuple[str, str, str], float] = {}
        for item in done:
            day = self.day(float(item["started"]))
            outside = self._outside(item)
            for hub in item.get("hubs") or ():
                if hub not in self.hubs:
                    continue
                amounts[(day, hub, "transmissions")] += 1
                amounts[(day, hub, "transmission_seconds")] += float(item.get("seconds") or 0)
                if item.get("kerchunk"):
                    amounts[(day, hub, "transmission_kerchunks")] += 1
                if outside is not None:
                    heard = seen.setdefault((day, hub), set())
                    heard.add(outside)
                    talkers[(day, hub, "outside_talkers")] = len(heard)
        return amounts, talkers

    def rebuild(self, history: Any, now: float) -> None:
        """Recount today from the stored Last heard rows (``HistoryStore``), keeping transmitter time.

        Past days are never recounted: their rows may already be pruned.
        """
        day = self.day(now)
        start, end = day_bounds(day, self.tz)
        # Fork feature (QSOs): back far enough to see whether the first traffic today goes on from yesterday's.
        context = REBUILD_CONTEXT + self.qso_quiet
        rows = [row for row in history.between(self.watched, start - context, end) if not row.get("live")]
        mine = [row for row in rows if row["started"] >= start]
        merged = self._transmissions(rows, end)
        found = [item for item in merged if item["started"] >= start]
        seen: dict[tuple[str, str], set[str]] = {}
        amounts, talkers = self._tally(mine, found, seen)
        self.qsos = QsoCounter(self.hubs, self.repeaters or (), self.qso_quiet, self.day)
        qsos, longest, lengths = self.qsos.add(merged)
        for key, amount in qsos.items():
            if key[0] == day:
                amounts[key] += amount
        longest = {key: value for key, value in longest.items() if key[0] == day}
        # A stretch begun yesterday was counted then, as far as it went; it only holds off a new one now.
        self.qsos.close_before(day)
        values = {(node, metric): value for (_day, node, metric), value in {**amounts, **talkers, **longest}.items()}
        self.store.replace_day(day, values, keep=KEPT_ON_REBUILD, lengths=lengths)
        self._talkers = {key: heard for key, heard in self._talkers.items() if key[0] != day}
        self._talkers.update(seen)
        # After a restore, air time counts on from the restored readings, which match the restored totals.
        self._load_readings()

    def _transmissions(self, rows: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
        """``network.transmissions`` over a whole day, a burst of overlapping key-ups at a time.

        Echoes join an origin only when their spans overlap, so bursts separated
        by quiet gaps merge alone; one merge over a busy day is quadratic.
        """
        found: list[dict[str, Any]] = []
        burst: list[dict[str, Any]] = []
        burst_end = 0.0
        for row in sorted(rows, key=lambda item: item["started"]):
            if burst and row["started"] > burst_end + 2 * ECHO_SLACK:
                found += self._merge(burst, now)
                burst = []
            burst_end = max(burst_end, row["ended"]) if burst else row["ended"]
            burst.append(row)
        if burst:
            found += self._merge(burst, now)
        return found

    def _merge(self, rows: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
        return transmissions(
            rows, self.watched, self.hubs, now=now, kerchunk_seconds=self.kerchunk_seconds, repeaters=self.repeaters
        )

    def observe_tx(self, snapshot: Mapping[str, Any], now: float) -> None:
        """Measure transmitter time from one poll; it is saved by ``flush``.

        A poll only sees the transmitter's state, so time between two polls
        counts in full when both saw it keyed and half when one did. Gaps over
        TX_GAP (polling stalled, or the node was unreadable) count nothing.
        """
        node = str(snapshot.get("node"))
        if not snapshot.get("online"):
            self._tx_seen.pop(node, None)
            return
        keyed = bool(snapshot.get("tx_keyed"))
        before = self._tx_seen.get(node)
        self._tx_seen[node] = (keyed, now)
        if before is None:
            return
        was_keyed, then = before
        gap = now - then
        if not (was_keyed or keyed) or gap <= 0 or gap > TX_GAP or node in self._readings:
            return
        self._tx_pending[(self.day(then), node, "tx_seconds")] += gap * (was_keyed + keyed) / 2

    def observe_air(self, node: str, counters: TxCounters | None, now: float) -> None:
        """Count app_rpt's TX time from one read (``airtime.parse_nodestat``); it is saved by ``flush``.

        The first reading is only a starting point: polling counted until then.
        None (refused, garbled, unanswered) forgets the reading, so polling
        measures the node again until app_rpt answers.
        """
        if node not in self.air_nodes:
            return
        if counters is None:
            if self._readings.pop(node, None) is not None:
                self._readings_forgotten.add(node)
            self._readings_changed.discard(node)
            return
        before = self._readings.get(node)
        self._readings[node] = Reading(counters, now)
        self._readings_changed.add(node)
        self._readings_forgotten.discard(node)
        if before is None:
            return
        then = before.read_at
        amount = counted(before.counters, counters, now - then, self.day(then) == self.day(now))
        if amount:
            self._read_pending[(self.day(now), node, "tx_seconds")] += amount

    def flush(self, now: float) -> bool:
        """Save measured transmitter time; True when there was any."""
        pending, self._tx_pending = self._tx_pending, defaultdict(float)
        air_seconds, self._read_pending = self._read_pending, defaultdict(float)
        readings = {node: self._readings[node] for node in self._readings_changed if node in self._readings}
        forget = self._readings_forgotten
        self._readings_changed, self._readings_forgotten = set(), set()
        # Talkers are only needed for days a key-up can still finish on.
        keep = {self.day(now), self.day(now - 86400)}
        self._talkers = {key: seen for key, seen in self._talkers.items() if key[0] in keep}
        if air_seconds or readings or forget:
            self.store.save_air(air_seconds, readings, forget)
        if not pending:
            return bool(air_seconds)
        self.store.add(pending)
        return True

    def _outside(self, item: Mapping[str, Any]) -> str | None:
        """The outside node a transmission came from, if it came from one."""
        source = str(item.get("source"))
        if item.get("kind") == "local" or source in self.watched:
            return None
        return source

    def today(self, now: float) -> dict[str, Any]:
        """Today's counters for every node: ``{"day", "nodes": {node: {metric: value}}}``.

        With hubs, also ``qso_quiet_seconds`` and ``net_minutes``, so the page can say what a QSO and a net are.
        """
        day = self.day(now)
        found = {"day": day, "nodes": self._fill(self._with_nets(self.store.rows(day, day), day, day))}
        if self.hubs:
            found["qso_quiet_seconds"] = self.qso_quiet
            found["net_minutes"] = self.net_minutes
        return found

    def range(self, first: str, last: str, by: str = "day", nodes: Sequence[str] | None = None) -> dict[str, Any]:
        """Totals from ``first`` to ``last`` (ISO days, inclusive) in periods of a day, week, month or year.

        Weeks run Monday to Sunday; the first and last periods are cut to the
        range. Counts and seconds are sums. Outside talkers are only known per
        day, so a period gives its busiest day's count as ``outside_talkers_peak``.
        """
        try:
            start, end = date.fromisoformat(first), date.fromisoformat(last)
        except (TypeError, ValueError) as exc:
            raise ValueError("from and to must be days like 2026-12-09") from exc
        if end < start:
            raise ValueError("to must not be before from")
        if (end - start).days >= MAX_RANGE_DAYS:
            raise ValueError(f"a range can be at most {MAX_RANGE_DAYS} days")
        if by not in PERIODS:
            raise ValueError(f"by must be one of {', '.join(PERIODS)}")
        nodes = self.watched if nodes is None else list(nodes)
        rows = self._with_nets(self.store.rows(start.isoformat(), end.isoformat()), start.isoformat(), end.isoformat())
        spans = [(low.isoformat(), high.isoformat()) for low, high in _periods(start, end, by)]
        starts = [low for low, _high in spans]
        inside: list[list[tuple[str, str, str, float]]] = [[] for _ in spans]
        for row in rows:
            inside[bisect_right(starts, row[0]) - 1].append(row)
        periods = [
            {"start": low, "end": high, "nodes": self._fill(found, nodes, peak=True)}
            for (low, high), found in zip(spans, inside)
        ]
        return {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "by": by,
            "periods": periods,
            "total": self._fill(rows, nodes, peak=True),
        }

    def _with_nets(
        self, rows: list[tuple[str, str, str, float]], first: str, last: str,
    ) -> list[tuple[str, str, str, float]]:
        """The daily rows with nets split from the QSOs, by each QSO's kept length against ``net_minutes``.

        The stored QSO figures hold the nets; days counted before lengths were
        kept have no nets. A hub's longest QSO is the longest that isn't a net.
        """
        if not self.hubs:
            return rows
        found = self.store.qso_lengths(first, last, self.net_minutes * 60)
        hubs, taking_part = set(self.hubs), set(self.repeaters or ())
        measured = {(item.day, item.node) for item in found if item.node in hubs}
        split = [row for row in rows if not (row[2] in LONGEST and (row[0], row[1]) in measured)]
        # _fill sums each metric's rows, so negative rows take the nets out of the stored QSO figures
        # without matching them row by row (a day's stored row may be missing).
        for item in found:
            day, node = item.day, item.node
            if node in hubs:
                split += [(day, node, "nets", item.nets), (day, node, "qsos", -item.nets),
                          (day, node, "net_seconds", item.seconds), (day, node, "qso_seconds", -item.seconds),
                          (day, node, "qso_longest_seconds", item.longest or 0.0)]
            elif node in taking_part:
                split += [(day, node, "nets", item.nets), (day, node, "qsos", -item.nets)]
        return split

    def _blank(self, node: str, peak: bool = False) -> dict[str, float | int]:
        metrics = NODE_METRICS + (HUB_METRICS if node in self.hubs else ())
        if self.hubs and self.repeaters is not None and node in self.repeaters:
            metrics += REPEATER_METRICS
        return {(f"{metric}_peak" if peak and metric in PEAKS else metric): 0 for metric in metrics}

    def _fill(
        self, rows: Iterable[tuple[str, str, str, float]], nodes: Sequence[str] | None = None, peak: bool = False
    ) -> dict[str, dict]:
        nodes = self.watched if nodes is None else nodes
        found = {node: self._blank(node, peak) for node in nodes}
        for _day, node, metric, value in rows:
            if node not in found:
                continue
            if metric in PEAKS:
                name = f"{metric}_peak" if peak else metric
                found[node][name] = _value(metric, max(found[node].get(name, 0), value))
            elif metric in LONGEST:
                found[node][metric] = _value(metric, max(found[node].get(metric, 0), value))
            else:
                found[node][metric] = _value(metric, found[node].get(metric, 0) + value)
        return found


def _periods(start: date, end: date, by: str) -> list[tuple[date, date]]:
    """Calendar periods covering [start, end], each cut to the range."""
    found = []
    cursor = start
    while cursor <= end:
        if by == "day":
            following = cursor + timedelta(days=1)
        elif by == "week":
            following = cursor + timedelta(days=7 - cursor.weekday())
        elif by == "month":
            following = date(cursor.year + cursor.month // 12, cursor.month % 12 + 1, 1)
        else:
            following = date(cursor.year + 1, 1, 1)
        found.append((cursor, min(end, following - timedelta(days=1))))
        cursor = following
    return found
