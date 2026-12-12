"""Poll AMI, keep the last-heard log, and scan favorites stats once.

Configured nodes are polled continuously while the last-heard log is on, so
key-ups are recorded with no browser open. With the log off, AMI is only
polled while someone is watching. Favorites activity comes from the public
AllStar stats API at up to 30 per-node requests per minute.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import aiohttp

from . import access, demo
from . import repeater_health  # Fork feature (repeater health)
from .airtime import AirTimeReader  # Fork feature (air time)
from .actions import DONE, FAILED, REFUSED, ActionLog
from .commands import action_command, check_command, refuses_advanced
from .schedule import ACTIONS, Job, ScheduleStore, due_minutes
from .admin import ASTERISK_ACTIONS, AdminTools
from .dvswitch import DVSwitch
from .sounds import POLITE_WAIT, SCOPES, Sounds
from .ami import AmiDown, AmiError, AmiNotSent, AmiPool
from .astdb import NodeDirectory
from .auth import AuthStore
from .config import Settings
from .favorites import load_file
from .history import LOCAL, HistoryStore, KeyTracker, Keyup  # Fork feature (link classes): LOCAL
from .keyevents import KeyEvents, KeyListener, event_hosts  # Fork feature (exact key-ups)
from .last_over import LastOvers  # Fork feature (not since joining)
from .rxmeter import COMMANDS as RX_METER_COMMANDS, RxMeter  # Fork feature (RX level meter)
from .totals import DailyTotals, TotalsStore, zone
from .isp import IspLookup
from .link_class import ClassRule, LinkClasses  # Fork feature (link classes)
from .sessions import CLASS_METRICS, SessionStore, SessionTracker, parse_allowlist
from .network import NetworkTracker, transmissions
from .parser import build_snapshot, describe_node, node_status, parse_voter, tx_state
from .stats import RETRY_AFTER_MAX, STATS_NODE_URL, Sample, StatsCache, StatsLimiter, parse_stats_payload
from .verbs import Verbs

log = logging.getLogger("smelite")

_UPTIME_RE = re.compile(r"(\d+)")
POLITE_POLL = 0.5
POLITE_CLEAR = 1.5
SEND_TIMEOUT = 2.0
LOOP_RETRY = 5.0
# Fork feature (last heard by origin): how far around a key-up to look for the
# rest of its transmission, and the poll interval repeaters get.
HEARD_CONTEXT = 300.0
# Last heard is public, so one request reads at most this many stored rows in a pass
# (its own nodes' rows and the context around them together), in at most HEARD_PASSES passes.
HEARD_ROW_BUDGET = 6000
HEARD_PASSES = 3
REPEATER_POLL = 0.4
# Fork feature (daily totals): how often measured transmitter time is saved.
TOTALS_FLUSH = 60.0
# Fork feature (connection history): how often allowlists are reread and open sessions saved.
ALLOWLIST_REFRESH = 300.0
SESSIONS_FLUSH = 60.0


class Hub:
    """One websocket fan-out. Status is public; commands are not on this socket."""

    def __init__(self):
        self.clients: dict[Any, set[str]] = {}
        self.transports: dict[Any, Any] = {}
        self.snapshots: dict[str, dict] = {}
        # Keyed by (watched node, voter id); a voter id need not be a node anyone subscribes to.
        self.voters: dict[tuple[str, str], dict] = {}
        self.activities: dict[str, dict] = {}
        # Fork feature (last heard by origin): live transmissions, each with the nodes that hear it.
        self.live_heard: list[dict] = []
        self.network: dict | None = None
        self.network_view: dict | None = None
        self.today: dict | None = None
        # Fork feature (public limited): sockets that get no favorites activity, live or replayed.
        self.without_activities: set[Any] = set()
        # Fork feature (repeater health): each repeater's dot, sent only to sockets that may see host figures.
        self.repeater_health: dict[str, dict] = {}
        self.host_viewers: set[Any] = set()

    def add(self, ws: Any, transport: Any = None) -> None:
        self.clients[ws] = set()
        if transport is not None:
            self.transports[ws] = transport

    def hide_activities(self, ws: Any) -> None:
        """Fork feature (public limited): no favorites activity for this socket, live or replayed."""
        if ws in self.clients:
            self.without_activities.add(ws)

    def show_host(self, ws: Any) -> None:
        """Fork feature (repeater health): this socket may get repeaters' health dots (``limited_view.may_see_host``)."""
        if ws in self.clients:
            self.host_viewers.add(ws)

    def remove(self, ws: Any) -> None:
        self.clients.pop(ws, None)
        self.transports.pop(ws, None)
        self.without_activities.discard(ws)
        self.host_viewers.discard(ws)  # Fork feature (repeater health)

    def subscribe(self, ws: Any, nodes: set[str]) -> None:
        if ws in self.clients:
            self.clients[ws] = nodes

    def wanted(self) -> set[str]:
        found: set[str] = set()
        for nodes in self.clients.values():
            found |= nodes
        return found

    async def _send(self, ws: Any, payload: dict) -> bool:
        try:
            await asyncio.wait_for(ws.send_json(payload), SEND_TIMEOUT)
            return True
        except asyncio.TimeoutError:
            # A reader that stopped draining; close() would wait on the same full buffer.
            log.info("websocket: dropped a client that stopped reading")
            transport = self.transports.get(ws)
            if transport is not None:
                transport.abort()
            return False
        except (ConnectionError, RuntimeError, OSError):
            return False

    async def publish(self, payload: dict, only: str | None = None, skip: set[Any] | frozenset[Any] = frozenset()) -> None:
        # Fork feature (public limited): ``skip`` keeps favorites activity off some sockets.
        targets = [ws for ws, nodes in list(self.clients.items()) if (only is None or only in nodes) and ws not in skip]
        if not targets:
            return
        sent = await asyncio.gather(*(self._send(ws, payload) for ws in targets))
        for ws, ok in zip(targets, sent):
            if not ok:
                self.remove(ws)

    async def publish_node(self, snapshot: dict) -> None:
        # Fork fix (connection history): link IP addresses never go out on the socket, on any site.
        snapshot = _without_addresses(snapshot)
        # Fork fix (host vars): host vars stay off the socket (and the replay copy).
        snapshot = _without_host_vars(snapshot)
        self.snapshots[snapshot["node"]] = snapshot
        await self.publish({"type": "snapshot", "data": snapshot}, only=snapshot["node"])

    async def publish_voter(self, owner: str, node: str, payload: dict) -> None:
        self.voters[(owner, node)] = payload
        await self.publish({"type": "voter", "node": node, "data": payload}, only=owner)

    async def publish_stats(self, payload: dict) -> None:
        self.activities[payload["node"]] = payload
        await self.publish({"type": "stats", "data": payload}, skip=self.without_activities)

    async def publish_heard(self, done: list[dict], live: list[dict]) -> None:
        """Send finished and live transmissions to each page watching a node that heard them."""
        before = self.live_heard
        self.live_heard = live
        touched = {node for item in (*done, *live, *before) for node in item["heard_on"]}
        targets = [(ws, nodes) for ws, nodes in list(self.clients.items()) if nodes & touched]
        if not targets:
            return
        sent = await asyncio.gather(*(self._send(ws, _heard_for(nodes, done, live)) for ws, nodes in targets))
        for (ws, _nodes), ok in zip(targets, sent):
            if not ok:
                self.remove(ws)

    async def publish_network(self, payload: dict) -> None:
        """Fork feature (node roles): send every page the hubs each repeater is in."""
        self.network = payload
        await self.publish({"type": "network", "data": payload})

    async def publish_network_view(self, view: dict) -> None:
        """Fork feature (repeater strip): each hub's talkers and the repeaters needing a card, on change only."""
        if view == self.network_view:
            return
        self.network_view = view
        await self.publish({"type": "network_view", "data": view})

    async def publish_rx_level(self, node: str, level: dict | None) -> None:
        """Fork feature (RX level meter): a repeater's RX level to the pages watching it; None clears it."""
        await self.publish({"type": "rx_level", "node": node, "data": level}, only=node)

    async def publish_repeater_health(self, node: str, health: dict | None) -> None:
        """Fork feature (repeater health): a repeater's dot to the pages watching it that may see host figures, on
        change only; None clears it."""
        if self.repeater_health.get(node) == health:
            return
        if health is None:
            self.repeater_health.pop(node, None)
        else:
            self.repeater_health[node] = health
        hidden = set(self.clients) - self.host_viewers
        await self.publish({"type": "repeater_health", "node": node, "data": health}, only=node, skip=hidden)

    async def publish_today(self, payload: dict) -> None:
        """Fork feature (daily totals): today's counters for every node, on change only."""
        if payload == self.today:
            return
        self.today = payload
        await self.publish({"type": "today", "data": payload})

    async def replay(self, ws: Any) -> None:
        nodes = self.clients.get(ws, set())
        messages = []
        if self.network is not None:
            messages.append({"type": "network", "data": self.network})
        if self.network_view is not None:
            messages.append({"type": "network_view", "data": self.network_view})
        if self.today is not None:
            messages.append({"type": "today", "data": self.today})
        heard = _heard_for(nodes, [], self.live_heard)
        if heard["live"]:
            messages.append(heard)
        for node in nodes:
            if node in self.snapshots:
                messages.append({"type": "snapshot", "data": self.snapshots[node]})
            for (owner, voter), payload in list(self.voters.items()):
                if owner == node:
                    messages.append({"type": "voter", "node": voter, "data": payload})
            if node in self.repeater_health and ws in self.host_viewers:  # Fork feature (repeater health)
                messages.append({"type": "repeater_health", "node": node, "data": self.repeater_health[node]})
        if ws not in self.without_activities:  # Fork feature (public limited)
            for payload in list(self.activities.values()):
                messages.append({"type": "stats", "data": payload})
        for message in messages:
            if not await self._send(ws, message):
                self.remove(ws)
                return


def _without_addresses(snapshot: dict) -> dict:
    """A copy of a snapshot without the links' IP addresses: the page never shows them, and anyone may watch.

    Fork feature (connection history): operators read addresses from the sessions API instead.
    """
    conns = snapshot.get("conns")
    if not conns:
        return snapshot
    return {**snapshot, "conns": [{key: value for key, value in conn.items() if key != "ip"} for conn in conns]}


def _without_host_vars(snapshot: dict) -> dict:
    """A copy of a snapshot without the host's vars, and with ``status`` cut to the alert and weather the page shows.

    Fork fix (host vars): the rest (temperature, load, disk, uptime) stays on the server.
    """
    trimmed = {key: value for key, value in snapshot.items() if key != "vars"}
    if "status" in trimmed:
        trimmed["status"] = {key: value for key, value in trimmed["status"].items() if key in ("alert", "wx")}
    return trimmed


def _heard_for(nodes: set[str], done: list[dict], live: list[dict]) -> dict:
    """The ``heard`` message for one page: transmissions heard on any node it watches."""

    def pick(items: list[dict]) -> list[dict]:
        return [item for item in items if nodes.intersection(item["heard_on"])]

    return {"type": "heard", "done": pick(done), "live": pick(live)}


def _offline(node: str, desc: str, message: str) -> dict:
    return {
        "node": node,
        "desc": desc,
        "rx_keyed": False,
        "tx_keyed": False,
        "tx_extra": False,
        "remote_keyed": False,
        "remote_keyed_node": None,
        "uptime": None,
        "vars": {},
        "status": {},
        "conns": [],
        "direct": 0,
        "linked": 0,
        "online": False,
        "error": message,
        "tx": "idle",
    }


def _parse_uptime(raw: str) -> int | None:
    for line in raw.replace("\r", "").split("\n"):
        if "uptime" not in line.lower():
            continue
        match = _UPTIME_RE.search(line)
        if match:
            return int(match.group(1))
    return None


class Engine:
    def __init__(
        self,
        settings: Settings,
        auth: AuthStore,
        directory: NodeDirectory,
        history: HistoryStore | None = None,
        actions: ActionLog | None = None,
        schedule: ScheduleStore | None = None,
        # Fork feature (daily totals): its store.
        totals: TotalsStore | None = None,
        sessions: SessionStore | None = None,
    ):
        self.settings = settings
        self.auth = auth
        self.directory = directory
        self.history = history
        self.actions = actions
        self.schedule = schedule
        self.keys = KeyTracker()
        # Fork feature (last heard by origin): key-ups that ended in the last HEARD_CONTEXT seconds,
        # to place the echoes of a transmission.
        self._heard_recent: list[dict] = []
        # Fork feature (not since joining): each hub link's last over, for its row on the hub card.
        self.last_overs = LastOvers(history)
        self.network = NetworkTracker({node: settings.node_info(node) for node in settings.monitored_ids()})
        self._pruned_at = 0.0
        # Fork feature (daily totals): counts per day, kept forever.
        self.totals = totals
        self.daily = self._daily(totals)
        self._flushed_at = 0.0
        # Fork feature (air time): repeaters' TX time from app_rpt, read beside the polls.
        self.air_time = None if self.daily is None else AirTimeReader(
            self.daily.observe_air,
            demo=(lambda node, when: demo.demo_network.nodestat(node, when, self.daily.tz)) if settings.demo else None,
        )
        # Fork feature (exact key-ups): repeaters' local key-ups from app_rpt's AMI key events.
        hosts = event_hosts(settings, self.network.repeaters)
        self.key_listener = KeyListener(
            KeyEvents(self.keys, [node for _login, nodes in hosts for node in nodes]), hosts, self._keyups_done,
            connect=demo.demo_network.connect_events if settings.demo else None, after_poll=True,
        )
        # Fork feature (link classes): one class rule for sessions, hub rows and Last heard.
        self.class_rule = ClassRule.for_site(settings)
        self.session_store = sessions
        self.sessions = self._session_tracker(sessions) if settings.sessions_enabled else None
        # Fork feature (link classes): each live link's class by direction, with roles only.
        self.link_classes = LinkClasses(self.class_rule) if self.network.active else None
        self._allowlists: dict[str, set[str]] = {}
        self.admin = AdminTools(
            settings.admin_enabled or settings.demo,
            settings.admin_config_dir,
            settings.admin_log_file,
            settings.admin_helper,
            demo=settings.demo,
            smelite_dir=settings.config_dir,
        )
        self.sounds = Sounds(
            settings,
            self.admin.run_helper,
            demo=settings.demo,
            check_folder=lambda: self.admin.require_folder("sounds", settings.sounds_dir, "[sounds] directory"),
        )
        self.dvswitch = DVSwitch(settings.dvswitch_file, demo=settings.demo)
        self._demo_access: dict[tuple[str, str], dict[str, str]] = {}
        # Fork feature (manager verbs): the hub demo's links, changed by the link commands it accepts.
        # Fork feature (linked wording): with a repeater that leaves the hub for a net now and then.
        self.demo_links = demo.demo_network.LiveLinks(links=demo.demo_network.RUNNING_LINKS)
        self.verbs = Verbs(
            {node: settings.node_info(node) for node in settings.monitored_ids()},
            run=lambda command, local: self.run_command(command, local),
            read=lambda node: self._poll_node(node),
        )
        self.hub = Hub()
        self.pool = AmiPool()
        # Fork feature (RX level meter): repeaters' RxAudioStats while keyed, on connections of its own.
        self.rx_meter = RxMeter(self.hub.publish_rx_level, ask=self._demo_rx_stats if settings.demo else None)
        self.stats = StatsCache()
        self.stats_limit = StatsLimiter(gap=settings.stats_gap)
        self.http: aiohttp.ClientSession | None = None
        self.favorite_file = "favorites.ini"
        self.stop = asyncio.Event()
        self._uptime: dict[str, int | None] = {}
        self._ticks: dict[str, int] = {}
        self._echolink: dict[str, tuple[str, float]] = {}
        self._tasks: list[asyncio.Task] = []
        self._held: dict[tuple[str, ...], float] = {}
        self._polite: dict[str, asyncio.Task] = {}
        self.login_failures: dict[str, list[float]] = {}
        # Fork feature (action log): when each address's current login lockout was logged.
        self.login_lockouts: dict[str, float] = {}

    def describe(self, node: str) -> str:
        names = {key: value for key, (value, _stamp) in self._echolink.items()}
        rows = dict(self.directory.rows)
        if self.settings.demo:
            # Fork feature (hub demo network): the configured demo nodes' names.
            rows = {**demo.directory(self.settings.monitored_ids()), **rows}
        return describe_node(node, rows, self.settings.overrides, names)

    def _daily(self, store: TotalsStore | None) -> DailyTotals | None:
        """Fork feature (daily totals): the counter, in the configured time zone."""
        if store is None:
            return None
        try:
            tz = zone(self.settings.timezone)
        except ValueError as exc:
            log.warning("daily totals: %s; using the system's time zone", exc)
            tz = None
        return DailyTotals(
            store, self.settings.display_order(), self.network.hubs, tz, self.settings.kerchunk_seconds,
            repeaters=list(self.network.repeaters) if self.network.active else None,
            # Fork feature (air time): repeaters' TX time comes from app_rpt.
            air_nodes=list(self.network.repeaters),
            # Fork feature (QSOs).
            qso_quiet=self.settings.qso_quiet_seconds,
            # Fork feature (nets).
            net_minutes=self.settings.net_minutes,
        )

    async def start(self) -> None:
        # Fork feature (daily totals): recount today from Last heard.
        await self.rebuild_totals()
        # Read the allowlists before the first poll, so the links already up get the right class.
        await self.refresh_members()
        timeout = aiohttp.ClientTimeout(total=20)
        self.http = aiohttp.ClientSession(timeout=timeout)
        if self.settings.demo:
            # Fork feature (hub demo network): the configured demo nodes' names.
            self.directory.rows.update(demo.directory(self.settings.monitored_ids()))
        else:
            self.directory.load_files()
            try:
                await self.directory.refresh(self.http)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
                log.warning("node directory refresh failed: %s", exc)
        self._tasks = [
            asyncio.create_task(self._poll_loop(), name="poll"),
            asyncio.create_task(self._stats_loop(), name="stats"),
            asyncio.create_task(self._directory_loop(), name="directory"),
            asyncio.create_task(self._schedule_loop(), name="schedule"),
        ]
        # Fork feature (connection history): allowlists, saving and pruning.
        if self.sessions is not None:
            self._tasks.append(asyncio.create_task(self._sessions_loop(), name="sessions"))
        for task in self._tasks:
            task.add_done_callback(self._task_done)
        # Fork feature (exact key-ups): key events only feed Last heard.
        if self._recording():
            self.key_listener.start()

    def _task_done(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error("background task %s stopped: %s", task.get_name(), exc, exc_info=exc)
        elif not self.stop.is_set():
            log.error("background task %s stopped unexpectedly", task.get_name())

    async def close(self) -> None:
        self.stop.set()
        waiting = list(self._polite.values())
        for task in [*self._tasks, *waiting]:
            task.cancel()
        await asyncio.gather(*self._tasks, *waiting, return_exceptions=True)
        # Fork feature (exact key-ups): before Last heard closes.
        await self.key_listener.close()
        await self.rx_meter.close()  # Fork feature (RX level meter)
        await self.pool.close()
        # Fork feature (air time): stop NodeStat reads before the totals are saved.
        if self.air_time is not None:
            await self.air_time.close()
        if self.http is not None:
            await self.http.close()
        # Fork feature (daily totals): save the TX time measured so far.
        if self.daily is not None:
            await self._flush_totals(force=True)
        if self.history is not None:
            self.history.close()
        # Fork feature (daily totals).
        if self.totals is not None:
            self.totals.close()
        if self.session_store is not None:
            self._flush_sessions()
            self.session_store.close()
        if self.actions is not None:
            self.actions.close()
        if self.schedule is not None:
            self.schedule.close()

    def record(self, user: str, action: str, **fields: str) -> None:
        if self.actions is None:
            return
        try:
            self.actions.add(user, action, **fields)
        except sqlite3.Error as exc:
            log.warning("action log: could not record %s: %s", action, exc)

    def _recording(self) -> bool:
        return self.history is not None and self.settings.history_enabled

    async def _poll_loop(self) -> None:
        while not self.stop.is_set():
            interval = 1.0
            try:
                watched = self.hub.wanted()
                # Fork feature (node roles, connection history): the nodes that must be polled, watched or not.
                polled = self._polled(watched)
                if not polled:
                    await asyncio.sleep(1)
                    continue
                # Fork feature (last heard by origin): repeaters set the pace (REPEATER_POLL).
                interval = self._poll_interval(polled)
                # Hosts are polled side by side; nodes on one host still go in order.
                # Each host contains its own failure, so one host failing never cancels
                # another mid-request; the task group still awaits them all on shutdown.
                groups = self._host_groups(polled)
                # Forget hold-offs for groups that changed shape when the watched set did.
                self._held = {key: until for key, until in self._held.items() if list(key) in groups}
                async with asyncio.TaskGroup() as group_tasks:
                    for group in groups:
                        group_tasks.create_task(self._poll_group_guarded(group, watched))
                self._prune()
                # Fork feature (daily totals): save TX time once a minute.
                await self._flush_totals()
            except Exception:
                log.exception("poll: cycle failed; retrying in %.0f seconds", LOOP_RETRY)
                interval = LOOP_RETRY
            await asyncio.sleep(interval)

    def _polled(self, watched: set[str]) -> set[str]:
        polled = set(watched)
        # Fork feature (connection history): sessions are recorded with no page open, like Last heard.
        if self._recording() or self.sessions is not None:
            polled |= set(self.settings.monitored_ids())
        elif watched:
            # Hub membership needs every hub and repeater, whichever of them the page shows.
            polled |= set(self.network.nodes())
        return polled

    def _poll_interval(self, polled: set[str]) -> float:
        interval = 1.0
        for node_id in polled:
            # Fork feature (last heard by origin): a repeater's receiver has no timer, so poll it fast.
            if node_id in self.network.repeaters:
                interval = min(interval, REPEATER_POLL)
                continue
            cfg = self.settings.node_by_id(node_id)
            if cfg is not None:
                interval = min(interval, max(0.4, cfg.poll_interval))
        return interval

    def _host_groups(self, nodes: set[str]) -> list[list[str]]:
        groups: dict[Any, list[str]] = {}
        for node_id in sorted(nodes):
            cfg = self.settings.node_by_id(node_id)
            key = AmiPool.key(cfg.ami()) if cfg is not None and not self.settings.demo else ("node", node_id)
            groups.setdefault(key, []).append(node_id)
        return list(groups.values())

    async def _poll_group_guarded(self, nodes: list[str], watched: set[str]) -> None:
        """Poll one host group; after a failure, hold just that group off for LOOP_RETRY."""
        key = tuple(nodes)
        if time.monotonic() < self._held.get(key, 0.0):
            return
        try:
            await self._poll_group(nodes, watched)
        except Exception:
            log.exception("poll: %s failed; retrying in %.0f seconds", ", ".join(nodes), LOOP_RETRY)
            self._held[key] = time.monotonic() + LOOP_RETRY
        else:
            self._held.pop(key, None)

    async def _poll_group(self, nodes: list[str], watched: set[str]) -> None:
        for node_id in nodes:
            cfg = self.settings.node_by_id(node_id)
            snapshot = await self._poll_node(node_id)
            # Fork feature (link classes): the class on each link, before anyone sees it.
            if self.link_classes is not None:
                snapshot = self.link_classes.observe(snapshot)
            await self.hub.publish_node(snapshot)
            # Fork feature (repeater health): the dot, from the vars the socket never carries.
            await self._publish_health(snapshot)
            # Fork feature (node roles): hub membership.
            if self.network.observe(snapshot, time.time()):
                await self.hub.publish_network(self.network.payload())
            if self.network.active and node_id in self.network.nodes():
                # Fork feature (not since joining): forget links that left; last overs only while Last heard records them.
                self.last_overs.seen(snapshot)
                last_over = self.last_overs.lookup if self._recording() else None
                await self.hub.publish_network_view(self.network.live_view(time.time(), last_over))
            await self._record(snapshot)
            # Fork feature (air time): app_rpt's TX time, every nodestat_seconds.
            self._read_air_time(snapshot)
            # Fork feature (RX level meter).
            self._meter_rx(snapshot, watched)
            # Fork feature (connection history).
            self._track_sessions(snapshot)
            if cfg is not None and node_id == cfg.node and node_id in watched:
                for voter_node in cfg.voters:
                    payload = await self._poll_voter(voter_node)
                    await self.hub.publish_voter(node_id, voter_node, payload)

    async def _record(self, snapshot: dict) -> None:
        if not self._recording():
            return
        now = time.time()
        # Fork feature (exact key-ups): handovers between the key event listener and polls come first.
        early = self.key_listener.events.before_poll(snapshot, now)
        finished, changed = self.keys.observe(snapshot, now)
        self._stamp_classes([*self.keys.open.values(), *finished])  # Fork feature (link classes)
        # Fork feature (daily totals): TX time from every poll.
        if self.daily is not None:
            self.daily.observe_tx(snapshot, now)
        await self._keyups_done([*early, *finished], changed or bool(early), now)

    def _stamp_classes(self, keyups: list[Keyup]) -> None:
        """Fork feature (link classes): a link key-up keeps the class its link had when it started."""
        if self.link_classes is None:
            return
        for keyup in keyups:
            if not keyup.link_class and keyup.source != LOCAL:
                keyup.link_class = self.link_classes.of(keyup.node, keyup.source)
                # Fork feature (linked wording): and a Linked link's count of the nodes behind it.
                keyup.linked = self.link_classes.behind_of(keyup.node, keyup.source)

    # Fork feature (exact key-ups): store, publish and count finished key-ups, polled or from key events.
    async def _keyups_done(self, finished: list[Keyup], changed: bool, now: float) -> None:
        if not changed or not self._recording():
            return
        # Fork feature (last heard by origin): the stored ids, to publish whole transmissions.
        stored = set()
        for keyup in finished:
            try:
                stored.add(self.history.add(keyup).id)
            except sqlite3.Error as exc:
                log.warning("last heard: could not store a key-up on %s: %s", keyup.node, exc)
        self.last_overs.stored(keyup for keyup in finished if keyup.id in stored)  # Fork feature (not since joining)
        recent = [row for row in self._heard_recent if row["ended"] >= now - HEARD_CONTEXT]
        self._heard_recent = recent + [keyup.as_dict(now) for keyup in finished]
        merged = self._transmissions([*self._heard_recent, *self._live_rows(now)], now)
        done = [item for item in merged if item["id"] is not None and item["id"] in stored]
        await self.hub.publish_heard(done, [item for item in merged if item["live"]])
        if self.daily is not None:
            await self._count_totals([keyup.as_dict(now) for keyup in finished if keyup.id in stored], done, now)

    def _live_rows(self, now: float) -> list[dict]:
        return [keyup.as_dict(now) for keyup in self.keys.open.values()]

    def _transmissions(self, rows: list[dict], now: float) -> list[dict]:
        return transmissions(
            rows,
            self.settings.display_order(),
            self.network.hubs,
            now=now,
            kerchunk_seconds=self.settings.kerchunk_seconds,
            repeaters=list(self.network.repeaters) if self.network.active else None,
        )

    # Fork feature (daily totals): count what Last heard stores; pages with roles get today's counters.

    async def _count_totals(self, finished: list[dict], done: list[dict], now: float) -> None:
        try:
            counted = self.daily.count(finished, done)
        except sqlite3.Error as exc:
            log.warning("daily totals: could not count key-ups: %s", exc)
            return
        if counted:
            await self._publish_today(now)

    async def _flush_totals(self, force: bool = False) -> None:
        """Save transmitter time now and then, and move pages to a new day at midnight."""
        now = time.time()
        if self.daily is None or (not force and now - self._flushed_at < TOTALS_FLUSH):
            return
        self._flushed_at = now
        try:
            self.daily.flush(now)
        except sqlite3.Error as exc:
            log.warning("daily totals: could not save transmitter time: %s", exc)
            return
        await self._publish_today(now)

    # Fork feature (air time): start a repeater's NodeStat read when due (airtime.AirTimeReader); never waits.
    def _read_air_time(self, snapshot: dict) -> None:
        node_id = str(snapshot.get("node"))
        if self.air_time is None or not self._recording() or node_id not in self.network.repeaters:
            return
        if snapshot.get("online"):
            cfg = self.settings.node_by_id(node_id)
            login = cfg.ami() if cfg is not None else None
            self.air_time.ask(node_id, login, time.time(), self.settings.nodestat_seconds)

    # Fork feature (repeater health): a repeater's health dot from its own published machine stats.
    async def _publish_health(self, snapshot: dict) -> None:
        node_id = str(snapshot.get("node"))
        if node_id in self.network.repeaters:
            await self.hub.publish_repeater_health(node_id, repeater_health.summary(snapshot.get("vars") or {}))

    # Fork feature (RX level meter): read a metered repeater's RX level while its RX is keyed and a page watches it.
    def _meter_rx(self, snapshot: dict, watched: set[str]) -> None:
        node_id = str(snapshot.get("node"))
        if node_id not in self.network.repeaters:
            return
        driver = self.settings.node_info(node_id).rx_meter
        if not driver:
            return
        cfg = self.settings.node_by_id(node_id)
        keyed = bool(snapshot.get("online") and snapshot.get("rx_keyed")) and node_id in watched
        self.rx_meter.update(node_id, cfg.ami() if cfg is not None else None, RX_METER_COMMANDS[driver], keyed)

    # Fork feature (RX level meter): the hub demo answers the meter from its traffic script.
    @staticmethod
    async def _demo_rx_stats(node: str, _login: dict | None, command: str) -> str:
        return demo.demo_network.rx_stats(node, command, time.time())

    async def rebuild_totals(self) -> None:
        """Recount today from Last heard: at startup, and after a settings restore."""
        if self.daily is None or not self._recording():
            return
        try:
            self.daily.rebuild(self.history, time.time())
        except sqlite3.Error as exc:
            log.warning("daily totals: could not recount today: %s", exc)
            return
        await self._publish_today(time.time())

    async def _publish_today(self, now: float) -> None:
        payload = self.today_counters(now)
        if payload is not None:
            await self.hub.publish_today(payload)

    # Fork feature (repeater tile figures): shared with the startup data, so tiles show the counters at once.
    def today_counters(self, now: float) -> dict | None:
        """Today's counters as the socket's ``today`` message carries them, or None where the page shows none."""
        # The counters show only in the hub layout, so pages without roles get no new message.
        if self.daily is None or not self.network.active:
            return None
        try:
            return self.daily.today(now)
        except sqlite3.Error as exc:
            log.warning("daily totals: could not read today's counters: %s", exc)
            return None

    # Fork feature (connection history): sessions per link, their class, and counts by class in the daily totals.

    def _session_tracker(self, store: SessionStore | None) -> SessionTracker | None:
        if store is None:
            return None
        return SessionTracker(
            # Fork feature (link classes): the engine's class rule.
            store, self.settings.display_order(), self.network.hubs, self.class_rule,
            isp=IspLookup(self.settings.isp_database),
        )

    def _partners(self) -> set[str]:
        """Fork feature (partner hub model, ADR 0004): every hub and repeater with an operator tag."""
        return set(self.class_rule.partners)  # Fork feature (link classes): as the class rule has them

    def _track_sessions(self, snapshot: dict) -> None:
        if self.sessions is None:
            return
        try:
            opened = self.sessions.observe(snapshot, time.time())
        except sqlite3.Error as exc:
            log.warning("connection history: could not record links on %s: %s", snapshot.get("node"), exc)
            return
        if not opened or self.daily is None:
            return
        counts: dict[tuple[str, str, str], float] = {}
        for item in opened:
            key = (self.daily.day(item["connected"]), item["node"], CLASS_METRICS[item["class"]])
            counts[key] = counts.get(key, 0) + 1
        try:
            self.daily.store.add(counts)
        except sqlite3.Error as exc:
            log.warning("daily totals: could not count sessions: %s", exc)

    def _member_nodes(self) -> list[str]:
        """Whose allowlists make a Member: the hubs', or with no hubs every node's; never a partner's."""
        # Fork feature (partner hub model, ADR 0004): a partner's allowlist makes no Members.
        partners = self._partners()
        return [node for node in self.network.hubs or self.settings.monitored_ids() if node not in partners]

    async def refresh_members(self) -> None:
        """Reread the allowlists; a node that can't be read keeps its last list."""
        if self.sessions is None:
            return
        for node in self._member_nodes():
            if self.settings.demo:
                listed = {*demo.demo_network.ALLOWLIST.get(node, ()), *self._demo_access.get(("allowlist", node), {})}
                self._allowlists[node] = {entry.upper() for entry in listed}
                continue
            try:
                raw = await self.run_command(access.show_command("allow", node), node)
            except (AmiError, ValueError) as exc:
                log.warning("connection history: could not read allowlist/%s: %s", node, exc)
                continue
            if raw.startswith("Error:"):
                log.warning("connection history: could not read allowlist/%s: %s", node, raw[7:])
                continue
            self._allowlists[node] = parse_allowlist(raw, node)
        # Fork feature (link classes): one rule, so the same Members in sessions, on hub rows and in Last heard.
        self.class_rule.set_members(set().union(*(self._allowlists.get(node, set()) for node in self._member_nodes())))

    def _flush_sessions(self) -> None:
        if self.sessions is None:
            return
        try:
            self.sessions.flush()
        except sqlite3.Error as exc:
            log.warning("connection history: could not save open sessions: %s", exc)

    def reload_sessions(self) -> None:
        """Pick up the open sessions from the store again, after a settings restore replaced it."""
        if self.sessions is not None:
            self.sessions.reload()

    async def _sessions_loop(self) -> None:
        read_at = time.monotonic()
        flushed_at = pruned_at = 0.0
        while not self.stop.is_set():
            now = time.monotonic()
            try:
                if now - read_at >= ALLOWLIST_REFRESH:
                    read_at = now
                    await self.refresh_members()
                if now - flushed_at >= SESSIONS_FLUSH:
                    flushed_at = now
                    self._flush_sessions()
                if now - pruned_at >= 3600:
                    pruned_at = now
                    removed = self.session_store.prune()
                    if removed:
                        log.info("connection history: removed %d sessions older than %d days", removed, self.session_store.keep_days)
            except Exception:
                log.exception("connection history: upkeep failed; retrying")
            await asyncio.sleep(5)

    def _prune(self) -> None:
        now = time.time()
        if not self._recording() or now - self._pruned_at < 3600:
            return
        self._pruned_at = now
        try:
            removed = self.history.prune(now)
        except sqlite3.Error as exc:
            log.warning("last heard: could not remove old entries: %s", exc)
            return
        if removed:
            log.info("last heard: removed %d entries older than %d days", removed, self.history.keep_days)

    def heard(self, nodes: list[str], limit: int, kerchunks: bool = True) -> dict:
        """Last heard for these nodes: one row per transmission heard on any of them (ADR 0001).

        Fork feature (last heard by origin): transmissions, not one row per node.
        """
        if not self._recording():
            return {"enabled": False, "items": [], "live": []}
        now = time.time()
        limit = max(1, min(limit, 500))
        # One transmission is a row on each node that heard it, and hidden kerchunks
        # use up rows too, so read more until the limit is met, the log runs out, or the budget is spent.
        most = HEARD_ROW_BUDGET // 2
        wanted = min(limit * max(1, len(self.settings.display_order())), most)
        for _ in range(HEARD_PASSES):
            own = self.history.recent(nodes, wanted)
            merged = self._heard_from(own, nodes, kerchunks, now, HEARD_ROW_BUDGET - len(own))
            done = [item for item in merged if not item["live"]]
            if len(done) >= limit or len(own) < wanted or wanted >= most:
                break
            wanted = min(wanted * 4, most)
        return {"enabled": True, "items": done[:limit], "live": [item for item in merged if item["live"]]}

    def _heard_from(self, own: list[dict], nodes: list[str], kerchunks: bool, now: float, room: int) -> list[dict]:
        """The transmissions heard on ``nodes`` among these stored rows of theirs, live ones included.

        ``room`` is how many more stored rows may be read for the context around them.
        """
        watched = self.settings.display_order()
        rows = {row["id"]: row for row in own}
        if own and (self.network.active or any(row["source"] in watched for row in own)):
            # The origins and echoes around these rows on every node, back to the oldest row here,
            # so an echo near the cut-off still finds its origin.
            since = min(row["started"] for row in own) - HEARD_CONTEXT
            context = self.history.since(watched, since, limit=max(1, room))
            rows.update((row["id"], row) for row in context)
            if len(context) >= room:
                # The budget cut the context short: rows older than it would lose their origins.
                floor = min(row["started"] for row in context)
                rows = {key: row for key, row in rows.items() if row["started"] >= floor}
        merged = self._transmissions([*rows.values(), *self._live_rows(now)], now)
        wanted = set(nodes)
        merged = [item for item in merged if wanted.intersection(item["heard_on"])]
        if not kerchunks:
            merged = [item for item in merged if not item["kerchunk"]]
        return merged

    async def _poll_node(self, node_id: str) -> dict:
        if self.settings.demo:
            # Fork feature (manager verbs): the demo's links, as link commands left them.
            snapshot = demo.snapshot(node_id, links=self.demo_links)
            snapshot["tx"] = tx_state(snapshot)
            snapshot["status"] = node_status(snapshot["vars"])
            return snapshot
        cfg = self.settings.node_by_id(node_id)
        desc = self.describe(node_id)
        if cfg is None:
            return _offline(node_id, desc, "node is not configured")
        self._ticks[node_id] = self._ticks.get(node_id, 0) + 1
        tick = self._ticks[node_id]

        async def read(client):
            xstat = await client.rpt_status(node_id, "XStat")
            saw = await client.rpt_status(node_id, "SawStat")
            uptime = self._uptime.get(node_id)
            if tick % 10 == 1:
                uptime = _parse_uptime(await client.command("core show uptime seconds"))
                self._uptime[node_id] = uptime
            return xstat, saw, uptime

        try:
            xstat, saw, uptime = await self.pool.call(cfg.ami(), read)
        except AmiError as exc:
            # The failed connect was already logged; skip the repeats while waiting to retry.
            (log.debug if isinstance(exc, AmiDown) else log.warning)("AMI poll failed for %s: %s", node_id, exc)
            return _offline(node_id, desc, "Asterisk manager is not answering")
        if "response: error" in xstat.lower() and "conn:" not in xstat.lower():
            return _offline(node_id, desc, "node did not return status")
        await self._remember_echolink(cfg, xstat)
        snapshot = build_snapshot(
            node_id,
            xstat,
            saw,
            desc=self.describe(node_id),
            database={**self.directory.rows},
            overrides=self.settings.overrides,
            echolink={key: value for key, (value, _stamp) in self._echolink.items()},
            uptime=uptime,
        )
        snapshot["tx"] = tx_state(snapshot)
        return snapshot

    async def _remember_echolink(self, cfg, xstat: str) -> None:
        now = time.time()
        needed = []
        for line in xstat.splitlines():
            match = re.search(r"\b(3\d{6})\b", line)
            if not match:
                continue
            node = match.group(1)
            cached = self._echolink.get(node)
            if cached and now - cached[1] < 300:
                continue
            needed.append(node)
        for node in needed[:3]:
            el_id = node[-6:].lstrip("0") or "0"

            async def lookup(client, el_id=el_id):
                return await client.command(f"echolink dbget nodename {el_id}")

            try:
                raw = await self.pool.call(cfg.ami(), lookup)
            except AmiError:
                return
            name = "EchoLink"
            for row in raw.splitlines():
                if "|" in row:
                    parts = row.split("|")
                    if len(parts) > 1 and parts[1].strip():
                        name = parts[1].strip() + " · EchoLink"
                        break
            self._echolink[node] = (name, now)

    async def _poll_voter(self, node_id: str) -> dict:
        if self.settings.demo:
            return demo.voter(node_id)
        cfg = self.settings.node_by_id(node_id) or next(
            (item for item in self.settings.nodes if node_id in item.voters),
            None,
        )
        if cfg is None:
            return {"node": node_id, "voted": None, "clients": [], "error": "voter is not configured"}

        async def read(client):
            return await client.request(["ACTION: VoterStatus", f"NODE: {node_id}"])

        try:
            raw = await self.pool.call(cfg.ami(), read)
        except AmiError:
            return {"node": node_id, "voted": None, "clients": [], "error": "voter status unavailable"}
        payload = parse_voter(raw)
        payload["node"] = node_id
        return payload

    async def _stats_loop(self) -> None:
        while not self.stop.is_set():
            if not self.settings.stats_enabled:
                await asyncio.sleep(2)
                continue
            nodes = self.stats.stale_first(self._favorite_nodes())
            if not nodes:
                await asyncio.sleep(2)
                continue
            node = nodes[0]
            try:
                # Demo fetches never await, so the limiter is also what yields to the loop.
                await self.stats_limit.wait()
                activity = await self._fetch_stats(node)
                await self.hub.publish_stats(activity.as_dict())
            except Exception:
                log.exception("stats: update for %s failed; retrying in %.0f seconds", node, LOOP_RETRY)
                await asyncio.sleep(LOOP_RETRY)

    def _favorite_nodes(self) -> list[str]:
        try:
            items = load_file(self.settings.favorites_dir, self.favorite_file)
        except (OSError, ValueError, FileNotFoundError):
            return []
        found = []
        for item in items:
            if not item.node or not item.node.isdigit():
                continue
            number = int(item.node)
            if self.settings.demo or 2000 <= number < 2_000_000:
                found.append(item.node)
        return found

    def _retry_after(self, response: aiohttp.ClientResponse) -> float:
        raw = (response.headers.get("Retry-After") or "").strip()
        seconds = 15.0
        parsed = not raw  # a missing header is the normal default, not worth echoing
        if raw.isascii() and raw.isdigit():
            seconds, parsed = float(raw), True
        elif raw:
            try:
                when = parsedate_to_datetime(raw)
            except (TypeError, ValueError):
                when = None
            if when is not None and when.tzinfo is not None:
                seconds, parsed = (when - datetime.now(timezone.utc)).total_seconds(), True
        clamped = min(max(seconds, 0.0), RETRY_AFTER_MAX)
        if parsed and clamped == seconds:
            log.warning("stats: rate limited, backing off %.0f seconds", clamped)
        else:
            log.warning("stats: rate limited, backing off %.0f seconds (Retry-After %.80r)", clamped, raw)
        return clamped

    async def _fetch_stats(self, node: str):
        now = time.time()
        if self.settings.demo:
            return self.stats.remember(demo.stats_for(node, now))
        if self.http is None:
            return self.stats.observe(Sample(node=node, error="stats client is not ready", at=now), now)
        url = STATS_NODE_URL.format(node=node)
        try:
            async with self.http.get(url) as response:
                if response.status == 429:
                    await self.stats_limit.backoff(self._retry_after(response))
                    return self.stats.observe(Sample(node=node, error="stats rate limit", at=now), now)
                if response.status != 200:
                    return self.stats.observe(Sample(node=node, error=f"stats HTTP {response.status}", at=now), now)
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            return self.stats.observe(Sample(node=node, error="stats unavailable", at=now), now)
        try:
            sample = parse_stats_payload(node, payload, now)
        except (AttributeError, TypeError, ValueError):
            sample = Sample(node=node, error="stats unparseable", at=now)
        return self.stats.observe(sample, now)

    async def _directory_loop(self) -> None:
        while not self.stop.is_set():
            if not self.settings.demo and self.directory.needs_refresh() and self.http is not None:
                try:
                    await self.directory.refresh(self.http)
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
                    log.warning("node directory refresh failed: %s", exc)
                except Exception:
                    log.exception("node directory refresh failed")
            await asyncio.sleep(30)

    async def _schedule_loop(self) -> None:
        last = time.time()
        while not self.stop.is_set():
            await asyncio.sleep(10)
            try:
                now = time.time()
                if now < last - 3600:
                    log.warning("schedule: the clock went back %.0f seconds; carrying on from now", last - now)
                    last = now
                minutes = due_minutes(last, now)
                # Advance last after each successful minute so a later failure
                # does not replay earlier minutes. After the final minute in a
                # batch, jump to ``now`` so the current wall-clock minute is not
                # reconsidered on the next tick (due_minutes starts after last).
                # Minutes older than CATCH_UP_MINUTES are dropped by design.
                done = max(last, now)
                if self.schedule is None or not minutes:
                    last = done
                    continue
                for index, moment in enumerate(minutes):
                    await self.run_due(moment)
                    last = done if index + 1 == len(minutes) else moment.timestamp()
            except Exception:
                log.exception("schedule: cycle failed; retrying")

    async def run_due(self, moment: datetime) -> None:
        """Run every job set for this minute; a one-time job turns itself off."""
        # Materialize first so a mid-scan store error cannot leave some jobs done
        # and still retry the whole minute.
        jobs = list(self.schedule.jobs())
        for job in jobs:
            if not job.runs_at(moment):
                continue
            try:
                await self.run_scheduled(job)
            except Exception:
                log.exception("schedule: job %s failed", job.id)
            finally:
                if job.date:
                    try:
                        self.schedule.set_enabled(job.id, False)
                    except Exception:
                        log.exception("schedule: could not disable one-time job %s", job.id)

    async def run_scheduled(self, job: Job, *, by: str = "", peer: str = "schedule") -> str:
        """Run one job as its owner, store the result, and log it."""
        result = await self._run_job(job)
        self.schedule.finished(job.id, time.time(), result)
        what = job.target or job.sound or job.template
        log.info("schedule: job %s (%s %s on %s) %s", job.id, job.action, what, job.node, result)
        self.record(
            by or job.owner,
            f"scheduled {ACTIONS.get(job.action, job.action).lower()}",
            node=job.node,
            target=what,
            detail=" · ".join(filter(None, [job.note, result])),
            peer=peer,
            # Fork feature (action log): a skipped job is refused, one Asterisk rejected failed.
            result=REFUSED if result.startswith("skipped") else FAILED if result.startswith("failed") else DONE,
        )
        return result

    async def _run_job(self, job: Job) -> str:
        owner = self.auth.get_user(job.owner)
        if owner is None:
            return f"skipped: the account {job.owner} was removed"
        if job.node not in self.settings.monitored_ids() or not owner.can_command(job.node):
            return f"skipped: {job.owner} may not control {job.node}"
        # Fork feature (Advanced drawer): rechecked when it runs, for jobs saved before roles were set.
        if refuses_advanced(self.settings, owner, job.action):
            return f"skipped: only admins may schedule {ACTIONS.get(job.action, job.action).lower()} on a hub network"
        try:
            if job.action == "play":
                await self.play_sound(job.node, self.sounds.resolve(job.sound), job.scope, job.owner)
                return f"played {job.sound}"
            if job.action == "command":
                if job.template not in {item.command for item in self.settings.commands}:
                    return "skipped: that command is no longer in commands.ini"
                built = action_command("custom", job.node, job.target or None, template=job.template)
            else:
                built = action_command(job.action, job.node, job.target or None, permanent=job.permanent)
            check_command(built)
            output = await self.run_command(built, job.node)
        except (AmiError, ValueError) as exc:
            return f"failed: {exc}"
        first = output.strip().splitlines()[0] if output.strip() else "OK"
        return "failed: " + first[7:] if first.startswith("Error: ") else f"ran {built} ({first})"

    async def access_lists(self, local: str) -> dict:
        if self.settings.demo:
            lists = {
                name: [{"node": node, "comment": comment} for node, comment in sorted(self._demo_access.get((name, local), {}).items())]
                for name in access.LISTS
            }
        else:
            raw = []
            for name in access.LISTS:
                raw.append(await self.run_command(access.show_command(name, local), local))
            lists = access.parse_lists("\n".join(raw), local)
        for rows in lists.values():
            for row in rows:
                row["desc"] = self.describe(row["node"])
        return lists

    async def access_change(self, local: str, which: str, remote: str, comment: str, add: bool) -> None:
        command = access.put_command(which, local, remote, comment) if add else access.del_command(which, local, remote)
        if self.settings.demo:
            # Fork feature (hub demo network): a read-only login refuses list changes.
            if demo.refuses(local):
                raise AmiError(demo.command_result(command, local))
            name = access._list(which)
            bucket = self._demo_access.setdefault((name, local), {})
            if add:
                bucket[remote] = comment or "added from SM-Elite"
            else:
                bucket.pop(remote, None)
            return
        result = await self.run_command(command, local)
        lowered = result.lower()
        if lowered.startswith("error") or "fail" in lowered:
            raise AmiError(result)

    def node_busy(self, local: str) -> bool:
        snapshot = self.hub.snapshots.get(local) or {}
        return bool(snapshot.get("rx_keyed") or snapshot.get("remote_keyed"))

    async def play_sound(
        self, local: str, path: str, scope: str, actor: str, polite: bool = False, label: str = "",
    ) -> bool:
        """Play now and return True, or with ``polite`` on a busy node, wait in the background and return False."""
        verb = SCOPES.get(scope)
        if verb is None:
            raise ValueError("pick where to play it")
        if polite and self.node_busy(local):
            if local in self._polite:
                raise ValueError(f"an announcement is already waiting for {local} to clear")
            task = asyncio.create_task(
                self._play_when_clear(local, path, scope, actor, label or path), name=f"polite-{local}",
            )
            self._polite[local] = task
            task.add_done_callback(lambda _task: self._polite.pop(local, None))
            return False
        await self._play(local, path, scope, actor)
        return True

    async def _play(self, local: str, path: str, scope: str, actor: str) -> None:
        log.info("sound: %s played %s on %s (%s)", actor, path, local, scope)
        result = await self.run_command(check_command(f"rpt {SCOPES[scope]} {local} {path}"), local)
        if result.lower().startswith("error"):
            raise AmiError(result)

    async def _play_when_clear(self, local: str, path: str, scope: str, actor: str, name: str) -> None:
        deadline = time.monotonic() + POLITE_WAIT
        clear_since = None
        while time.monotonic() < deadline:
            await asyncio.sleep(POLITE_POLL)
            if self.node_busy(local):
                clear_since = None
            elif clear_since is None:
                clear_since = time.monotonic()
            elif time.monotonic() - clear_since >= POLITE_CLEAR:
                break
        else:
            log.warning("sound: %s on %s not played, the node stayed busy", name, local)
            self.record(actor, "sound not played", node=local, target=name, detail="the node stayed busy for 5 minutes")
            return
        try:
            await self._play(local, path, scope, actor)
        except (AmiError, OSError, ValueError) as exc:
            log.warning("sound: %s on %s failed after waiting: %s", name, local, exc)
            self.record(actor, "sound not played", node=local, target=name, detail=str(exc))

    async def asterisk_action(self, action: str, local: str, actor: str) -> str:
        command, done = ASTERISK_ACTIONS[action]
        log.warning("admin: %s ran %r via node %s", actor, command, local)
        try:
            result = await self.run_command(command, local)
        except AmiNotSent:
            # No connection, so nothing restarted; say so instead of reporting success.
            raise
        except AmiError:
            # A restart drops the manager connection as it takes effect.
            if action != "asterisk_restart":
                raise
            return done
        if result.lower().startswith("error"):
            raise AmiError(result)
        return done

    async def run_command(self, command: str, local: str) -> str:
        if self.settings.demo:
            # Fork feature (manager verbs): link commands change the demo's links.
            return demo.command_result(command, local, self.demo_links)
        cfg = self.settings.node_by_id(local)
        if cfg is None:
            raise AmiError("node is not configured")

        async def send(client):
            return await client.command(command)

        raw = await self.pool.call(cfg.ami(), send)
        lines = []
        messages = []
        for line in raw.replace("\r", "").split("\n"):
            line = line.strip()
            if line.lower().startswith("message:"):
                message = line.split(":", 1)[1].strip()
                # The Command action's header for its output, even an empty one: not a reason.
                if message.lower() != "command output follows":
                    messages.append(message)
                continue
            if not line or line.lower().startswith(("response:", "actionid:", "privilege:")):
                continue
            if line.lower().startswith("output:"):
                line = line.split(":", 1)[1].strip()
            lines.append(line)
        text = "\n".join(lines).strip()
        if "response: error" in raw.lower():
            # Fork fix (arakasi1/sm-elite#54): a refusal with no output gives its reason in Message:.
            return "Error: " + (text or "\n".join(filter(None, messages)) or "command was rejected")
        return text or "OK"
