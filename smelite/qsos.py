"""QSOs (fork feature): stretches of traffic on a hub between quiet gaps.

A transmission a hub heard directly that starts ``quiet`` seconds or more
after the hub's previous one ended begins a new stretch. A stretch holding at
least two overs (transmissions that aren't kerchunks) is a QSO. Kerchunks are
traffic, so they keep a stretch going, but they are not overs. A QSO counts on
the day its stretch started, as soon as its second over has ended. On RF we
can't tell who talked, so a QSO says that a conversation happened, not who
was in it. A repeater took part in a QSO when an over in it came from the
repeater's own receiver. A QSO's length runs from the start of its first
transmission to the end of its last; each hub keeps the total and the longest.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

QSO_QUIET = 300.0
# Overs a stretch needs to be a QSO: one over and silence is a call nobody answered.
QSO_OVERS = 2

Amounts = dict[tuple[str, str, str], float]


@dataclass
class Stretch:
    """Traffic on one hub with no gap of ``quiet`` seconds."""

    day: str
    started: float
    ended: float
    overs: int = 0
    # Repeaters with an over in it.
    repeaters: set[str] = field(default_factory=set)
    # The length already counted, once it is a QSO.
    seconds: float = 0.0
    # A stretch from an earlier day seen again after a restart: it was counted then, so it adds nothing.
    closed: bool = False


class QsoCounter:
    """The open stretch on each hub, and the counts each finished transmission adds.

    ``day`` gives the day a moment falls on.
    """

    def __init__(self, hubs: Sequence[str], repeaters: Iterable[str], quiet: float, day: Callable[[float], str]):
        self.hubs = list(hubs)
        self.repeaters = set(repeaters)
        self.quiet = quiet
        self.day = day
        self.open: dict[str, Stretch] = {}

    def add(self, done: Iterable[Mapping[str, Any]]) -> tuple[Amounts, Amounts]:
        """Take transmissions that just finished (``network.transmissions`` items).

        Returns the (day, node, metric) amounts they add, and each hub's
        longest QSO so far per day, which only ever grows.
        """
        amounts: Amounts = defaultdict(float)
        longest: Amounts = {}
        for item in sorted(done, key=lambda item: float(item["started"])):
            start = float(item["started"])
            end = float(item["ended"]) if item.get("ended") is not None else start + float(item.get("seconds") or 0)
            node = str(item.get("node"))
            repeater = node if item.get("kind") == "local" and node in self.repeaters else None
            for hub in item.get("hubs") or ():
                if hub not in self.hubs:
                    continue
                stretch = self.open.get(hub)
                if stretch is None or start - stretch.ended >= self.quiet:
                    stretch = self.open[hub] = Stretch(self.day(start), start, end)
                stretch.started = min(stretch.started, start)
                stretch.ended = max(stretch.ended, end)
                if stretch.closed:
                    continue
                if not item.get("kerchunk"):
                    _over(stretch, hub, repeater, amounts)
                if stretch.overs >= QSO_OVERS:
                    length = stretch.ended - stretch.started
                    amounts[(stretch.day, hub, "qso_seconds")] += length - stretch.seconds
                    stretch.seconds = length
                    key = (stretch.day, hub, "qso_longest_seconds")
                    longest[key] = max(longest.get(key, 0.0), length)
        return amounts, longest

    def close_before(self, day: str) -> None:
        """Stop counting stretches that started before ``day``; traffic going on from them is still theirs."""
        for stretch in self.open.values():
            if stretch.day < day:
                stretch.closed = True


def _over(stretch: Stretch, hub: str, repeater: str | None, amounts: Amounts) -> None:
    """Count one over into a stretch: the QSO at its second over, and each repeater as it first takes part."""
    stretch.overs += 1
    joined = repeater is not None and repeater not in stretch.repeaters
    if joined:
        stretch.repeaters.add(repeater)
    if stretch.overs == QSO_OVERS:
        amounts[(stretch.day, hub, "qsos")] += 1
        for taking_part in stretch.repeaters:
            amounts[(stretch.day, taking_part, "qsos")] += 1
    elif stretch.overs > QSO_OVERS and joined:
        amounts[(stretch.day, repeater, "qsos")] += 1
