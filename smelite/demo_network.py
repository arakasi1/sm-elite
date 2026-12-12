"""A simulated linked network for the hub demo config (``config/hub-demo``).

A hub with two event hubs and a partner's own hub on its host, three
repeaters linked into the hub, and a partner repeater that sits in the partner
hub. The partner hub joins the club hub part of the time. Outside nodes and an
app client connect to the hub, an outside station to the partner hub, one
event hub has dialed out to an outside net (a Linked node), and the other has
a visitor now and then. In the running demo (``RUNNING_LINKS``), one repeater
leaves the hub for part of each visit cycle to sit on a statewide net it
dialed itself. The nets count the made-up nodes behind them in their dialers'
linked-node counts.
Traffic follows a one-minute script: RF key-ups that echo across every linked
node, outside talkers, IDs, and a kerchunk. Every snapshot is a function of
the clock, so all nodes agree about the same moment.

The repeaters' simulated AMI logins are read-only, so commands sent to them
are refused the way a real read-only login refuses them. Link commands the hub
accepts change a ``LiveLinks`` (one per Engine), so a Move shows on the page.
Each node answers ``NodeStat`` with the TX time the script gives it (air time).
Each repeater's session sends the key events its bursts make (exact key-ups),
including a short tap that app_rpt's kerchunk filter keeps off the air.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, tzinfo
from functools import cache
from typing import Any

from .airtime import format_duration
from .parser import describe_node

HUB, EVENT_1, EVENT_2 = "1993", "1994", "1995"
RIDGE, MESA, CANYON, PARTNER = "1990", "1991", "1992", "1996"
PARTNER_HUB = "1997"
NODES = frozenset({HUB, EVENT_1, EVENT_2, PARTNER_HUB, RIDGE, MESA, CANYON, PARTNER})
READ_ONLY = frozenset({RIDGE, MESA, CANYON, PARTNER})

PARTNER_STATION = "1985"
OUTSIDE, MONITOR, APP, EVENT_GUEST, VISITOR = "1981", "1982", "N0APP", "1983", "1984"
STATEWIDE = "1986"
# Fork feature (linked wording): made-up nodes behind each outside net, which their dialers count as linked.
BEHIND = {EVENT_GUEST: 12, STATEWIDE: 40}

# What run_command shows for "Response: Error" with no output, which is what
# a login without the command privilege gets back.
REFUSED = "Error: command was rejected"

DIRECTORY = {
    HUB: {"call": "N0HUB", "desc": "Demo network hub", "location": "Ridge County"},
    EVENT_1: {"call": "N0HUB", "desc": "Event 1", "location": "Ridge County"},
    EVENT_2: {"call": "N0HUB", "desc": "Event 2", "location": "Ridge County"},
    RIDGE: {"call": "N0RDG", "desc": "Ridge Hill 146.640", "location": "Ridge County"},
    MESA: {"call": "N0MSA", "desc": "Mesa Peak 147.100", "location": "Ridge County"},
    CANYON: {"call": "N0CYN", "desc": "Canyon Point 448.725", "location": "Ridge County"},
    PARTNER: {"call": "N0VLY", "desc": "Valley Radio Association 145.290", "location": "Valley Town"},
    PARTNER_HUB: {"call": "N0VRA", "desc": "Valley Radio Association hub", "location": "Valley Town"},
    PARTNER_STATION: {"call": "N0VLT", "desc": "Home station", "location": "Valley Town"},
    OUTSIDE: {"call": "N0OUT", "desc": "Home station", "location": "Elsewhere"},
    MONITOR: {"call": "N0MON", "desc": "Listening post", "location": "Far Away"},
    EVENT_GUEST: {"call": "N0NET", "desc": "Event net control", "location": "Fairgrounds"},
    VISITOR: {"call": "N0VIS", "desc": "Visiting node", "location": "Out of state"},
    STATEWIDE: {"call": "N0SWN", "desc": "Statewide net", "location": "Elsewhere"},
}

IPS = {
    HUB: "192.0.2.10", RIDGE: "192.0.2.11", MESA: "192.0.2.12", CANYON: "192.0.2.13",
    PARTNER: "198.51.100.20", PARTNER_HUB: "127.0.0.1", PARTNER_STATION: "198.51.100.21", OUTSIDE: "198.51.100.30",
    MONITOR: "198.51.100.31", APP: "203.0.113.40", EVENT_GUEST: "198.51.100.32", VISITOR: "198.51.100.33",
    STATEWIDE: "198.51.100.34",
}

# Fork feature (connection history): the hub's allowlist, so the demo has Members.
ALLOWLIST = {HUB: (OUTSIDE, APP)}

# Fork feature (repeater health): the repeaters' figures in the node status updater's format, as build_snapshot keeps
# them, so their health dots show green (Ridge Hill), amber (Mesa Peak, in °F) and red (Valley, no cpu_cores, so one
# core). Canyon Point publishes none and gets no dot.
VARS = {
    HUB: {"cpu_temp": "44.8", "cpu_load": "0.21", "DISK": "27%"},
    RIDGE: {
        "cpu_temp": "52 C", "cpu_load": "Load Average: 0.42, 0.37, 0.31", "cpu_up": "Up 3 weeks, 2 days, 5 hours",
        "DISK": "Disk - 29G 33% used, 19G remains", "cpu_cores": "4",
    },
    MESA: {
        "cpu_temp": "153 F", "cpu_load": "Load Average: 0.88, 0.71, 0.66", "cpu_up": "Up 6 days, 1 hour, 40 minutes",
        "DISK": "Disk - 14G 61% used, 5.4G remains", "cpu_cores": "4",
    },
    PARTNER: {
        "cpu_temp": "58 C", "cpu_load": "Load Average: 2.31, 2.05, 1.87", "cpu_up": "Up 41 minutes",
        "DISK": "Disk - 7.1G 92% used, 0.6G remains",
    },
}

TRAFFIC_CYCLE = 60.0
VISIT_CYCLE = 180.0


@dataclass(frozen=True)
class Link:
    """``caller`` dialed ``callee``: OUT on the caller's side, IN on the callee's."""

    caller: str
    callee: str
    mode: str = "Transceive"
    # Up only for this part of each VISIT_CYCLE; None means always up. A window that ends before it
    # starts wraps around the cycle's end.
    window: tuple[float, float] | None = None
    # When a link command made it (LiveLinks); None for the script's links.
    made: float | None = None
    # How long a made link shows as CONNECTING before it is established.
    connecting: float = 0.0

    def up(self, now: float) -> bool:
        """Whether the link is up at ``now``: always, or inside its window of each visit cycle."""
        if self.window is None:
            return True
        start, end = self.window
        phase = now % VISIT_CYCLE
        return start <= phase < end if start < end else (phase >= start or phase < end)

    def established(self, now: float) -> bool:
        """Whether the link has finished connecting at ``now``."""
        return self.made is None or now - self.made >= self.connecting

    def elapsed(self, now: float) -> int:
        """How long the link has been up, in whole seconds, as app_rpt's link timer shows it."""
        if self.made is not None:
            return int(max(0.0, now - self.made))
        if self.window is None:
            return int(7200 + now % 86400)
        return int((now % VISIT_CYCLE - self.window[0]) % VISIT_CYCLE)


@dataclass(frozen=True)
class Burst:
    """One key-up in the traffic script.

    ``rf``: the repeater's receiver keys, and the audio goes out on every link.
    ``link``: ``source`` (not simulated itself) talks into ``node``'s link.
    ``id``: the repeater transmits an ID or telemetry; nothing leaves it.
    ``tap``: the repeater's receiver keys too briefly for app_rpt's kerchunk filter to pass it:
    RX only, nothing transmitted (fork feature: exact key-ups).
    """

    start: float
    seconds: float
    kind: str
    node: str
    source: str = ""


LINKS = (
    Link(RIDGE, HUB),
    Link(MESA, HUB),
    Link(CANYON, HUB),
    Link(PARTNER_HUB, PARTNER),
    Link(PARTNER_HUB, HUB, window=(0, 120)),
    Link(PARTNER_STATION, PARTNER_HUB),
    Link(OUTSIDE, HUB),
    Link(MONITOR, HUB, mode="Monitor"),
    Link(APP, HUB),
    # Fork feature (link classes): Event 1 dialed the net, so the net is its Linked node.
    Link(EVENT_1, EVENT_GUEST),
    Link(VISITOR, EVENT_2, window=(150, 180)),
)

# Fork feature (linked wording): the running demo's links: the script's, with Canyon Point leaving the hub for
# 40 s of each visit cycle to sit on a net it dialed. Kept apart from LINKS, since tests that run in real time
# need every repeater in the hub all the time.
RUNNING_LINKS = (
    *(link for link in LINKS if link != Link(CANYON, HUB)),
    Link(CANYON, HUB, window=(165, 125)),
    Link(CANYON, STATEWIDE, window=(125, 165)),
)

TRAFFIC = (
    Burst(2, 5, "rf", RIDGE),
    Burst(10, 1.1, "rf", MESA),  # a kerchunk
    Burst(20, 0.05, "tap", RIDGE),  # a tap the kerchunk filter drops: only key events see it
    Burst(15, 8, "link", HUB, OUTSIDE),
    Burst(23, 2.5, "link", PARTNER_HUB, PARTNER_STATION),  # reaches the hub only while the partner hub is joined
    Burst(26, 3, "id", CANYON),
    Burst(30, 4, "link", CANYON, STATEWIDE),  # only heard while Canyon Point is on the statewide net
    Burst(32, 4, "link", HUB, APP),
    Burst(37, 4, "link", EVENT_2, VISITOR),  # only heard while the visitor is there
    Burst(40, 4, "rf", CANYON),
    Burst(43, 3, "rf", MESA),  # overlaps Canyon Point: two talkers at once
    Burst(47, 3, "link", EVENT_1, EVENT_GUEST),
    Burst(52, 3, "rf", PARTNER),  # reaches the hub only while the partner hub is joined
    Burst(57, 2, "id", RIDGE),
)


def refuses(node: str | None) -> bool:
    """True when the node's simulated AMI login is read-only."""
    return node in READ_ONLY


def links_at(now: float, links: LiveLinks | None = None) -> list[Link]:
    """The links up at ``now``: the script's, or ``links`` as link commands left them."""
    return links.at(now) if links is not None else [link for link in LINKS if link.up(now)]


LINK_COMMAND = re.compile(r"^rpt cmd (\S+) ilink (\d+)(?: (\S+))?$")
LINK_MODES = {2: "Monitor", 3: "Transceive", 8: "Local Monitor"}


class LiveLinks:
    """The demo network's links as link commands change them; one per Engine.

    It starts as the script's ``LINKS`` (or ``links``). A connect (ilink 2, 3, 8 and their
    permanent forms) adds a link that shows as CONNECTING for
    ``connect_seconds``; a disconnect (1 or 11) drops it whichever side
    dialed, and 6 drops all of the node's links. A part-time link that is
    dropped stays dropped. Only commands to the network's nodes change anything.
    """

    def __init__(self, connect_seconds: float = 1.0, read_only: frozenset[str] = READ_ONLY,
                 links: tuple[Link, ...] = LINKS):
        self.links = list(links)
        self.connect_seconds = connect_seconds
        self.read_only = read_only

    def refuses(self, node: str | None) -> bool:
        """Whether ``node``'s simulated AMI login is read-only."""
        return node in self.read_only

    def at(self, now: float) -> list[Link]:
        """The links up at ``now``."""
        return [link for link in self.links if link.up(now)]

    def apply(self, command: str, local: str | None, now: float) -> None:
        """Carry out a link command sent through ``local``'s login; anything else changes nothing."""
        match = LINK_COMMAND.match(" ".join(command.split()))
        if not match or match.group(1) not in NODES or match.group(1) != local:
            return
        node, code, other = match.group(1), int(match.group(2)), match.group(3)
        between = [link for link in self.links if {link.caller, link.callee} == {node, other}]
        if code == 6:
            self.links = [link for link in self.links if node not in (link.caller, link.callee)]
        elif code % 10 == 1 and other:
            self.links = [link for link in self.links if link not in between]
        elif code % 10 in LINK_MODES and other and not any(link.up(now) for link in between):
            self.links = [link for link in self.links if link not in between]
            self.links.append(Link(node, other, LINK_MODES[code % 10], made=now, connecting=self.connect_seconds))


def _neighbors(node: str, links: list[Link]) -> list[str]:
    found = []
    for link in links:
        if link.caller == node:
            found.append(link.callee)
        elif link.callee == node:
            found.append(link.caller)
    return found


@dataclass
class _Effect:
    rx: set[str]
    tx: set[str]
    telemetry: set[str]
    keyed: set[tuple[str, str]]  # (node, the link its audio arrives on)


def _spread(burst: Burst, at: float, live: LiveLinks | None = None) -> _Effect:
    """What one burst keys across the network, with the links up at ``at``."""
    effect = _Effect(set(), set(), set(), set())
    links = [link for link in links_at(at, live) if link.established(at)]
    if burst.kind == "tap":
        effect.rx.add(burst.node)
        return effect
    if burst.kind == "id":
        effect.tx.add(burst.node)
        effect.telemetry.add(burst.node)
        return effect
    if burst.kind == "rf":
        effect.rx.add(burst.node)
        effect.tx.add(burst.node)
        queue = deque([(burst.node, "")])
    else:
        if burst.source not in _neighbors(burst.node, links):
            return effect
        effect.keyed.add((burst.node, burst.source))
        effect.tx.add(burst.node)
        queue = deque([(burst.node, burst.source)])
    seen = {burst.node, burst.source}
    # app_rpt relays a link's audio to every other link; outside nodes are not simulated past one hop.
    while queue:
        here, came_from = queue.popleft()
        for there in _neighbors(here, links):
            if there == came_from:
                continue
            effect.keyed.add((there, here))
            if there in NODES and there not in seen:
                seen.add(there)
                effect.tx.add(there)
                queue.append((there, here))
    return effect


def _bursts(now: float) -> list[tuple[float, float, Burst]]:
    """Each burst that started in the last two cycles, as (start, end, burst)."""
    base = now - now % TRAFFIC_CYCLE
    found = []
    for cycle in (base - 2 * TRAFFIC_CYCLE, base - TRAFFIC_CYCLE, base):
        for burst in TRAFFIC:
            start = cycle + burst.start
            if start <= now:
                found.append((start, start + burst.seconds, burst))
    return found


def snapshot(node: str, now: float, links: LiveLinks | None = None) -> dict[str, Any]:
    """One of the network's nodes at ``now``, as ``build_snapshot`` would give it."""
    rx = tx = telemetry = False
    keyed: set[str] = set()
    since_key: dict[str, float] = {}
    since_unkey: dict[str, float] = {}
    for start, end, burst in _bursts(now):
        effect = _spread(burst, start, links)
        live = now < end
        if live:
            rx = rx or node in effect.rx
            tx = tx or node in effect.tx
            telemetry = telemetry or node in effect.telemetry
        for owner, source in effect.keyed:
            if owner != node:
                continue
            since_key[source] = min(since_key.get(source, now - start), now - start)
            if live:
                keyed.add(source)
            else:
                since_unkey[source] = min(since_unkey.get(source, now - end), now - end)
    conns = []
    up = links_at(now, links)
    for link in up:
        if node not in (link.caller, link.callee):
            continue
        other = link.callee if link.caller == node else link.caller
        up_for = link.elapsed(now)
        conns.append({
            "node": other,
            "desc": describe_node(other, DIRECTORY),
            "ip": IPS.get(other),
            "reconnects": 0,
            "direction": "OUT" if link.caller == node else "IN",
            "elapsed": _hms(up_for),
            "state": "ESTABLISHED" if link.established(now) else "CONNECTING",
            "mode": link.mode,
            "ptt": other in keyed,
            "since_key": _heard(since_key.get(other), up_for),
            "since_unkey": _heard(since_unkey.get(other), up_for),
        })
    # Most recently keyed first, as the AMI parser orders them.
    conns.sort(key=lambda row: (1, 0, row["node"]) if row["since_key"] < 0 else (0, row["since_key"], row["node"]))
    remote = next((row["node"] for row in conns if row["ptt"]), None)
    return {
        "node": node,
        "desc": describe_node(node, DIRECTORY),
        "rx_keyed": rx,
        "tx_keyed": tx,
        "tx_extra": telemetry,
        "remote_keyed": remote is not None,
        "remote_keyed_node": remote,
        "uptime": 86400 + int(now) % 40000,
        "vars": dict(VARS.get(node, {})),
        "conns": conns,
        "direct": len(conns),
        "linked": _reachable(node, up),
        "online": True,
        "error": None,
    }


# Fork feature (exact key-ups): the key events the script's bursts send. TX drops after the courtesy tone and tail.
TX_TAIL = 0.9


def key_events(nodes: set[str] | frozenset[str], after: float, until: float) -> list[tuple[float, str, str, int]]:
    """The key events ``nodes`` send in (``after``, ``until``], as (time, node, event, value), in order."""
    found = []
    base = after - after % TRAFFIC_CYCLE
    while base <= until:
        for burst in TRAFFIC:
            if burst.node not in nodes or burst.kind == "link":
                continue
            start, end = base + burst.start, base + burst.start + burst.seconds
            if burst.kind in ("rf", "tap"):
                found += [(start, burst.node, "RPT_RXKEYED", 1), (end, burst.node, "RPT_RXKEYED", 0)]
            if burst.kind == "rf":
                found += [(start, burst.node, "RPT_TXKEYED", 1), (end + TX_TAIL, burst.node, "RPT_TXKEYED", 0)]
            if burst.kind == "id":
                found += [(start, burst.node, "RPT_TXKEYED", 1), (end, burst.node, "RPT_TXKEYED", 0)]
        base += TRAFFIC_CYCLE
    return sorted(event for event in found if after < event[0] <= until)


def event_frame(node: str, event: str, value: int) -> str:
    """An event as app_rpt sends it to a login with ``read = call``."""
    return (f"Event: {event}\r\nPrivilege: call,all\r\nNode: {node}\r\nChannel: Radio/usb_{node}\r\n"
            f"EventValue: {value}\r\n\r\n")


class EventSession:
    """A repeater's demo AMI session with events on: the script's key events, sent as they happen."""

    def __init__(self, nodes: list[str]) -> None:
        self.nodes = frozenset(nodes) & READ_ONLY
        self.after = time.time()
        self.queue: deque[tuple[float, str, str, int]] = deque()
        self.pong = False

    async def read(self, timeout: float) -> str:
        """The next event as it happens, a Pong after a ping, or TimeoutError after ``timeout`` of quiet."""
        if self.pong:
            self.pong = False
            return "Response: Success\r\nPing: Pong\r\n\r\n"
        if not self.queue:
            until = self.after + timeout
            self.queue.extend(key_events(self.nodes, self.after, until))
            self.after = until
            if not self.queue:
                await asyncio.sleep(max(0.0, until - time.time()))
                raise TimeoutError
        when, node, event, value = self.queue.popleft()
        await asyncio.sleep(max(0.0, when - time.time()))
        return event_frame(node, event, value)

    async def ping(self) -> None:
        """Answer on the next read, as Asterisk does."""
        self.pong = True

    def close(self) -> None:
        """Log off: nothing more is sent."""
        self.queue.clear()


async def connect_events(_login: dict[str, Any], nodes: list[str]) -> EventSession:
    """Log in to the demo's repeaters with events on."""
    return EventSession(nodes)


# When the demo's app_rpt "started", for TxTimeSinceSystemInitialization: fixed, so it never drops.
STARTED = datetime(2026, 1, 1).timestamp()


@cache
def _tx_spans(node: str) -> tuple[tuple[float, float], ...]:
    """When ``node``'s transmitter is keyed in one VISIT_CYCLE by the script's links, merged."""
    spans = []
    for base in range(0, int(VISIT_CYCLE), int(TRAFFIC_CYCLE)):
        for burst in TRAFFIC:
            start = base + burst.start
            if node in _spread(burst, start).tx:
                spans.append((start, start + burst.seconds))
    merged: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _tx_until(node: str, when: float) -> tuple[float, int]:
    """TX seconds and key-ups from the epoch to ``when``, by whole visit cycles plus the part one."""
    spans = _tx_spans(node)
    cycles, into = divmod(when, VISIT_CYCLE)
    seconds = cycles * sum(end - start for start, end in spans)
    seconds += sum(max(0.0, min(end, into) - start) for start, end in spans)
    keyups = int(cycles) * len(spans) + sum(1 for start, _end in spans if start <= into)
    return seconds, keyups


# Fork feature (RX level meter): each repeater's talker, as (average power, peak) in dBFS, and the carrier under
# it (CTCSS tone and noise, which the driver measures too), the quietest frame. Ridge Hill's talker is hot and
# clips; Mesa Peak's barely rises above its carrier. The demo's repeaters run usbradio, so a simpleusb command
# finds no driver.
RX_LEVELS = {RIDGE: (-7.0, -0.1), MESA: (-31.0, -14.0), CANYON: (-18.0, -5.0), PARTNER: (-15.0, -4.0)}
RX_CARRIER = {RIDGE: -30.0, MESA: -33.0, CANYON: -28.0, PARTNER: -27.0}
# How far a talker's loudest 20 ms frame stands above its average power, in dB.
RX_LOUDEST_OVER_AVG = 6.0


def rx_stats(node: str, command: str, now: float) -> str:
    """``node``'s reply to an RxAudioStats command at ``now``: its talker's level while RX is keyed, else silence."""
    if not command.startswith("radio "):
        word = command.split()[0]
        return (f"Response: Success\r\nOutput: No such command '{command}' "
                f"(type 'core show help {word}' for other possible commands)\r\n\r\n")
    avg, peak = RX_LEVELS.get(node, (-96.0, -96.0))
    carrier = RX_CARRIER.get(node, -96.0)
    if not snapshot(node, now).get("rx_keyed"):
        avg, peak, carrier = -96.0, -96.0, -96.0
    # Speech: a slow swing of a few dB, the same for everyone who reads it at that moment.
    swing = 3.0 * math.sin(now * 2.1) + 1.5 * math.sin(now * 5.3)
    avg = min(0.0, avg + swing) if avg > -96 else avg
    peak = min(0.0, peak + swing / 2) if peak > -96 else peak
    clips = 12 if peak >= -0.5 else 0
    line = (f"RxAudioStats: Pk {peak:5.1f}  Avg Pwr {avg:3.0f}  Min {min(carrier, avg):3.0f}  "
            f"Max {min(0.0, avg + RX_LOUDEST_OVER_AVG):3.0f}  dBFS  ClipCnt {clips}")
    return f"Response: Success\r\nOutput: {line}\r\n\r\n"


def nodestat(node: str, now: float, tz: tzinfo | None = None) -> str:
    """``node``'s NodeStat reply at ``now``: TX time from the script, today in ``tz`` and since STARTED.

    Link commands don't change it; the counts follow the script's links.
    """
    if node not in NODES:
        return "Response: Error\r\nMessage: RptStatus unknown or missing node\r\n\r\n"
    day = datetime.fromtimestamp(now, tz)
    midnight = datetime(day.year, day.month, day.day, tzinfo=tz).timestamp()
    total, keyups = _tx_until(node, now)
    at_midnight, keyups_before = _tx_until(node, midnight)
    at_start, keyups_at_start = _tx_until(node, STARTED)
    lines = {
        "Response": "Success",
        "IsRemoteBase": "NO",
        "NodeState": "0",
        "SignalOnInput": "NO",
        "TransmitterKeyed": "NO",
        "KeyupsToday": keyups - keyups_before,
        "KeyupsSinceSystemInitialization": keyups - keyups_at_start,
        "TxTimeToday": format_duration(total - at_midnight),
        "TxTimeSinceSystemInitialization": format_duration(total - at_start),
    }
    return "".join(f"{key}: {value}\r\n" for key, value in lines.items()) + "\r\n"


def _reachable(node: str, links: list[Link]) -> int:
    seen = {node}
    queue = deque([node])
    while queue:
        here = queue.popleft()
        for there in _neighbors(here, links):
            if there not in seen:
                seen.add(there)
                queue.append(there)
    return len(seen) - 1 + sum(BEHIND.get(there, 0) for there in seen)


def _heard(since: float | None, up_for: int) -> float:
    """A link timer, or -1 (never) when the key-up came before the link was made."""
    if since is None or since > up_for:
        return -1
    return round(since, 1)


def _hms(seconds: int) -> str:
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
