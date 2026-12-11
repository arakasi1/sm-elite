"""Exact RF key-ups from app_rpt's AMI key events (arakasi1/sm-elite#53).

The listener's handlers get events and session changes with the time each one
arrived; polls go through the engine's usual record path. Every time is given,
so nothing here waits on the clock.
"""

import asyncio
import tempfile
import textwrap
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite import demo_network
from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.history import HistoryStore
from smelite.keyevents import KeyEvents, KeyListener, parse_message
from smelite.monitor import Engine
from smelite.server import heard
from smelite.totals import TotalsStore

DENVER = ZoneInfo("America/Denver")
HUB, RIDGE, MESA = "1993", "1990", "1991"
NOON = datetime(2026, 12, 9, 12, 0, tzinfo=DENVER).timestamp()


def frame(event, node, value):
    """An event as app_rpt's rpt_manager_trigger sends it (Asterisk adds Event and Privilege)."""
    return (
        f"Event: {event}\r\nPrivilege: call,all\r\nNode: {node}\r\nChannel: Radio/usb_{node}\r\n"
        f"EventValue: {value}\r\nLastKeyedTime: Wed Dec  9 11:58:41 2026\r\n"
        f"LastTxKeyedTime: Wed Dec  9 11:58:42 2026\r\n\r\n"
    )


def node(number, role="", host=None, **info):
    return NodeConfig(node=number, host=host or f"host-{number}", port=5038, user="ro", password="x",
                      label=number, network=NodeInfo(role=role, **info))


class KeyEventCase(unittest.IsolatedAsyncioTestCase):
    def nodes(self):
        return [node(HUB, "hub"), node(RIDGE, "repeater"), node(MESA, "repeater")]

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.history = HistoryStore(root / "history.db")
        self.store = TotalsStore(root / "totals.db")
        self.engine = Engine(Settings(timezone="America/Denver", nodes=self.nodes()), auth=None,
                             directory=SimpleNamespace(rows={}), history=self.history, totals=self.store)
        self.listener = self.engine.key_listener

    async def asyncTearDown(self):
        self.history.close()
        self.store.close()
        self.tmp.cleanup()

    async def up(self, when, *nodes):
        await self.listener.up(list(nodes or (RIDGE,)), NOON + when)

    async def down(self, when, *nodes):
        await self.listener.down(list(nodes or (RIDGE,)), NOON + when)

    async def rx(self, when, value, number=RIDGE, event="RPT_RXKEYED"):
        await self.listener.receive(parse_message(frame(event, number, value)), NOON + when)

    async def settle(self, when):
        await self.listener.settle(NOON + when)

    async def poll(self, when, rx, number=RIDGE, online=True):
        snapshot = {"node": number, "online": online, "rx_keyed": rx, "conns": []}
        with mock.patch("smelite.monitor.time.time", return_value=NOON + when):
            await self.engine._record(snapshot)

    def rows(self, number=RIDGE):
        """Stored local key-ups on ``number`` as (start, end) offsets from NOON, oldest first."""
        rows = self.history.between([number], 0, NOON * 2)
        return [(round(row["started"] - NOON, 1), round(row["ended"] - NOON, 1))
                for row in rows if row["source"] == "local"]

    def today(self, number=RIDGE):
        return self.engine.daily.today(NOON + 600)["nodes"][number]


class EventKeyupTests(KeyEventCase):
    async def test_a_20_ms_pair_with_no_tx_is_one_kerchunk_timed_by_the_events(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.rx(1.02, 0)
        await self.settle(1.2)
        # Last heard keeps tenths of a second.
        self.assertEqual(self.rows(), [(1.0, 1.0)])
        today = self.today()
        self.assertEqual((today["keyups"], today["kerchunks"]), (1, 1))

    async def test_start_and_end_are_when_the_events_arrived_not_when_polled_or_settled(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.poll(1.3, True)
        await self.rx(3.5, 0)
        await self.poll(3.7, False)
        await self.settle(9.0)
        self.assertEqual(self.rows(), [(1.0, 3.5)])
        today = self.today()
        self.assertEqual((today["keyups"], today["kerchunks"], today["talk_seconds"]), (1, 0, 2.5))

    async def test_tx_only_events_record_nothing(self):
        await self.up(0)
        for when, value, event in ((1.0, 1, "RPT_TXKEYED"), (1.0, 1, "RPT_ETXKEYED"),
                                   (4.0, 0, "RPT_ETXKEYED"), (4.1, 0, "RPT_TXKEYED")):
            await self.rx(when, value, event=event)
        await self.settle(9.0)
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.engine.keys.open, {})

    async def test_a_1_within_100_ms_of_the_0_continues_the_key_up(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.rx(2.0, 0)
        await self.rx(2.05, 1)
        await self.rx(3.0, 0)
        await self.settle(9.0)
        self.assertEqual(self.rows(), [(1.0, 3.0)])

    async def test_a_1_more_than_100_ms_after_the_0_is_a_new_key_up(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.rx(2.0, 0)
        await self.rx(2.2, 1)
        await self.rx(3.0, 0)
        await self.settle(9.0)
        self.assertEqual(self.rows(), [(1.0, 2.0), (2.2, 3.0)])
        self.assertEqual(self.today()["keyups"], 2)

    async def test_a_pair_in_one_read_with_one_time_is_still_one_kerchunk(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.rx(1.0, 0)
        await self.settle(1.2)
        self.assertEqual(self.rows(), [(1.0, 1.0)])
        self.assertEqual(self.today()["kerchunks"], 1)

    async def test_while_listening_polled_rx_adds_no_key_up(self):
        await self.up(0)
        await self.poll(0.5, False)
        await self.rx(1.0, 1)
        for step in range(1, 6):
            await self.poll(1.0 + step * 0.4, True)
        await self.rx(3.4, 0)
        await self.poll(3.6, False)
        await self.settle(9.0)
        self.assertEqual(self.rows(), [(1.0, 3.4)])
        self.assertEqual(self.today()["keyups"], 1)

    async def test_a_listened_key_up_shows_live_until_it_ends(self):
        await self.up(0)
        await self.rx(1.0, 1)
        self.assertEqual([keyup.node for keyup in self.engine.keys.live(RIDGE)], [RIDGE])
        await self.rx(2.0, 0)
        await self.settle(2.2)
        self.assertEqual(self.engine.keys.live(RIDGE), [])


class HandoverTests(KeyEventCase):
    """Exactly one of the listener and the poll owns a node's local key-up, and a change of owner never splits one."""

    async def test_a_drop_mid_key_up_that_the_next_poll_still_hears_carries_on_from_the_event_start(self):
        await self.up(0)
        await self.poll(0.5, False)
        await self.rx(1.0, 1)
        await self.down(2.0)
        await self.poll(2.3, True)
        await self.poll(2.7, True)
        await self.poll(3.1, False)
        self.assertEqual(self.rows(), [(1.0, 3.1)])
        self.assertEqual(self.today()["keyups"], 1)

    async def test_a_drop_mid_key_up_that_the_next_poll_does_not_hear_ends_at_the_drop(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.down(2.0)
        await self.poll(2.3, False)
        self.assertEqual(self.rows(), [(1.0, 2.0)])
        await self.poll(2.7, False)
        self.assertEqual(self.today()["keyups"], 1)

    async def test_a_drop_while_waiting_out_the_debounce_ends_at_the_0(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.rx(1.5, 0)
        await self.down(1.55)
        await self.poll(1.8, False)
        self.assertEqual(self.rows(), [(1.0, 1.5)])

    async def test_after_a_drop_polls_count_as_before(self):
        await self.up(0)
        await self.down(1.0)
        await self.poll(1.2, True)
        await self.poll(1.6, False)
        self.assertEqual(self.rows(), [(1.2, 1.6)])

    async def test_a_session_coming_up_under_a_polled_key_up_leaves_it_to_the_poll(self):
        await self.poll(1.0, True)
        await self.up(1.1)
        await self.rx(1.5, 0)  # the end of the poll's key-up: a leading 0, ignored
        await self.poll(1.8, False)
        self.assertEqual(self.rows(), [(1.0, 1.8)])
        await self.rx(3.0, 1)
        await self.poll(3.2, True)
        await self.rx(4.0, 0)
        await self.settle(4.2)
        await self.poll(4.4, False)
        self.assertEqual(self.rows(), [(1.0, 1.8), (3.0, 4.0)])
        self.assertEqual(self.today()["keyups"], 2)

    async def test_a_rekey_before_the_poll_saw_the_drop_ends_the_polls_key_up_at_the_0(self):
        await self.poll(1.0, True)
        await self.up(1.1)
        await self.rx(1.5, 0)
        await self.rx(1.7, 1)
        await self.poll(1.8, True)
        await self.rx(2.5, 0)
        await self.settle(3.0)
        await self.poll(3.0, False)
        self.assertEqual(self.rows(), [(1.0, 1.5), (1.7, 2.5)])

    async def test_a_key_up_a_poll_sees_just_before_its_1_after_connecting_counts_once(self):
        await self.up(0)
        await self.poll(0.2, True)
        await self.rx(0.25, 1)
        await self.poll(0.6, True)
        await self.rx(3.0, 0)
        await self.settle(3.5)
        await self.poll(3.6, False)
        self.assertEqual(self.rows(), [(0.2, 3.0)])
        self.assertEqual(self.today()["keyups"], 1)

    async def test_failed_polls_never_end_a_listened_key_up(self):
        await self.up(0)
        await self.rx(1.0, 1)
        await self.poll(2.0, False, online=False)
        await self.poll(40.0, False, online=False)
        await self.rx(41.0, 0)
        await self.settle(42.0)
        self.assertEqual(self.rows(), [(1.0, 41.0)])

    async def test_rx_already_keyed_when_the_session_came_up_is_counted_once_by_the_poll(self):
        await self.up(0)
        await self.poll(0.2, True)
        await self.poll(0.6, True)
        await self.poll(1.0, False)
        self.assertEqual(self.rows(), [(0.2, 1.0)])
        # The session still counts the next one.
        await self.rx(2.0, 1)
        await self.rx(2.6, 0)
        await self.settle(3.0)
        self.assertEqual(self.rows(), [(0.2, 1.0), (2.0, 2.6)])


class DeafLoginTests(KeyEventCase):
    """A login without read = call is accepted but sends no events."""

    async def test_rx_the_session_never_reported_falls_back_to_polling_once_with_one_warning(self):
        await self.up(0)
        await self.poll(0.4, False)
        with self.assertLogs("smelite.keyevents", "WARNING") as logs:
            for when in (0.8, 1.2, 1.6):
                await self.poll(when, True)
            await self.poll(2.0, False)
            await self.poll(5.0, True)
            await self.poll(5.4, False)
        self.assertEqual(len(logs.records), 1)
        self.assertIn(RIDGE, logs.output[0])
        self.assertEqual(self.rows(), [(0.8, 2.0), (5.0, 5.4)])
        self.assertEqual(self.today()["keyups"], 2)

    async def test_a_short_key_up_that_shows_it_counts_once_ending_where_the_poll_saw_it_end(self):
        await self.up(0)
        await self.poll(0.4, False)
        with self.assertLogs("smelite.keyevents", "WARNING"):
            await self.poll(0.8, True)
            for when in (1.2, 1.6, 2.0):
                await self.poll(when, False)
        self.assertEqual(self.rows(), [(0.8, 1.2)])

    async def test_a_reconnect_tries_the_listener_again(self):
        await self.up(0)
        await self.poll(0.4, False)
        with self.assertLogs("smelite.keyevents", "WARNING"):
            await self.poll(0.8, True)
            await self.poll(1.2, False)
            await self.poll(2.0, False)
        await self.down(2.5)
        await self.up(3.0)
        await self.poll(3.2, False)
        await self.rx(4.0, 1)
        await self.poll(4.2, True)
        await self.rx(4.5, 0)
        await self.settle(5.0)
        await self.poll(5.0, False)
        self.assertEqual(self.rows(), [(0.8, 1.2), (4.0, 4.5)])

    async def test_a_drop_while_suspecting_hands_the_key_up_to_the_poll(self):
        await self.up(0)
        await self.poll(0.4, False)
        await self.poll(0.8, True)
        await self.down(1.0)
        await self.poll(1.2, False)
        self.assertEqual(self.rows(), [(0.8, 1.0)])

    async def test_a_1_arriving_after_the_poll_saw_rx_is_not_deafness_and_starts_where_the_poll_saw_it(self):
        await self.up(0)
        await self.poll(0.4, False)
        with self.assertNoLogs("smelite.keyevents", "WARNING"):
            await self.poll(0.8, True)
            await self.poll(1.2, True)
            await self.rx(1.4, 1)
            await self.poll(1.6, True)
            await self.rx(2.5, 0)
            await self.settle(3.0)
            await self.poll(3.0, False)
        self.assertEqual(self.rows(), [(0.8, 2.5)])

    async def test_a_session_that_sent_any_event_for_the_node_is_not_deaf(self):
        await self.up(0)
        await self.rx(0.1, 0, event="RPT_TXKEYED")
        await self.poll(0.4, False)
        with self.assertNoLogs("smelite.keyevents", "WARNING"):
            await self.poll(0.8, True)
            await self.poll(1.2, True)
        self.assertEqual(self.rows(), [])


class RoutingTests(KeyEventCase):
    def nodes(self):
        return [node(HUB, "hub"), node(RIDGE, "repeater", host="shared"), node(MESA, "repeater", host="shared"),
                node("1992", "repeater", key_events=False)]

    def test_repeaters_on_one_host_share_one_session_and_key_events_no_opens_none(self):
        self.assertEqual([nodes for _login, nodes in self.listener.hosts], [[RIDGE, MESA]])

    async def test_each_event_lands_on_its_own_node(self):
        await self.up(0, RIDGE, MESA)
        await self.rx(1.0, 1, MESA)
        await self.rx(1.5, 1, RIDGE)
        await self.rx(2.0, 0, MESA)
        await self.rx(3.0, 0, RIDGE)
        await self.settle(4.0)
        self.assertEqual(self.rows(MESA), [(1.0, 2.0)])
        self.assertEqual(self.rows(RIDGE), [(1.5, 3.0)])

    async def test_events_for_other_nodes_are_ignored_and_key_events_no_polls_as_today(self):
        await self.up(0, RIDGE, MESA)
        for number in (HUB, "1992", "1981"):
            await self.rx(1.0, 1, number)
            await self.rx(2.0, 0, number)
        await self.settle(3.0)
        self.assertEqual(self.engine.keys.open, {})
        await self.poll(4.0, True, "1992")
        await self.poll(4.4, False, "1992")
        self.assertEqual(self.rows("1992"), [(4.0, 4.4)])


class NoRolesTests(KeyEventCase):
    def nodes(self):
        return [node("1998"), node("1999")]

    def test_a_site_without_roles_opens_no_sessions(self):
        self.assertEqual(self.listener.hosts, [])

    async def test_polls_count_as_today(self):
        await self.poll(1.0, True, "1999")
        await self.poll(1.4, False, "1999")
        self.assertEqual(self.rows("1999"), [(1.0, 1.4)])


class TotalsTests(KeyEventCase):
    """Daily totals and QSOs take event key-ups as they take polled ones, the startup recount included."""

    async def hub_poll(self, when, keyed, since):
        conn = {"node": RIDGE, "desc": "", "ptt": keyed, "state": "ESTABLISHED", "mode": "Transceive",
                "since_key": since if keyed else 9.0, "since_unkey": -1 if keyed else since}
        with mock.patch("smelite.monitor.time.time", return_value=NOON + when):
            await self.engine._record({"node": HUB, "online": True, "rx_keyed": False, "conns": [conn]})

    async def over(self, start, end):
        await self.rx(start, 1)
        await self.hub_poll(start + 0.3, True, 0.3)
        await self.rx(end, 0)
        await self.settle(end + 0.2)
        await self.hub_poll(end + 0.3, False, 0.3)

    async def test_overs_kerchunks_talk_time_and_qsos_match_after_a_recount(self):
        await self.up(0)
        await self.over(10.0, 14.0)
        await self.rx(16.0, 1)
        await self.rx(16.03, 0)
        await self.settle(16.2)
        await self.over(20.0, 25.0)
        live = self.engine.daily.today(NOON + 600)["nodes"]
        self.assertEqual({key: live[RIDGE][key] for key in ("keyups", "kerchunks")}, {"keyups": 3, "kerchunks": 1})
        self.assertAlmostEqual(live[RIDGE]["talk_seconds"], 9.0, places=1)
        self.assertEqual(live[HUB]["qsos"], 1)
        self.engine.daily.rebuild(self.history, NOON + 600)
        recounted = self.engine.daily.today(NOON + 600)["nodes"]
        for number in (RIDGE, HUB):
            for key in ("keyups", "kerchunks", "talk_seconds", "qsos"):
                self.assertAlmostEqual(recounted[number].get(key, 0), live[number].get(key, 0), places=1,
                                       msg=f"{number} {key}")


class FakeAmi:
    """A loopback Asterisk manager: banner, login, then events pushed by the test; Pings get a Pong."""

    def __init__(self):
        self.logins = []
        self.pings = 0
        self.writers = []
        self.connected = asyncio.Event()

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    def login(self, **extra):
        return {"host": "127.0.0.1", "port": self.port, "user": "ro", "password": "x", **extra}

    async def _serve(self, reader, writer):
        writer.write(b"Asterisk Call Manager/7.0.3\r\n")
        raw = await reader.readuntil(b"\r\n\r\n")
        self.logins.append(parse_message(raw.decode()))
        writer.write(b"Response: Success\r\nMessage: Authentication accepted\r\n\r\n")
        await writer.drain()
        self.writers.append(writer)
        self.connected.set()
        try:
            while raw := await reader.readuntil(b"\r\n\r\n"):
                if b"Ping" in raw:
                    self.pings += 1
                    writer.write(b"Response: Success\r\nPing: Pong\r\n\r\n")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def push(self, *frames):
        writer = self.writers[-1]
        writer.write("".join(frames).encode())
        await writer.drain()

    def drop(self):
        self.writers[-1].transport.abort()
        self.connected.clear()

    async def close(self):
        self.server.close()
        for writer in self.writers:
            writer.transport.abort()
        await self.server.wait_closed()


async def until(condition, timeout=5.0):
    """Wait for ``condition()`` to hold: on state, never a fixed time."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


class ListenerTests(unittest.IsolatedAsyncioTestCase):
    """The listener's own AMI session, over a real socket."""

    async def asyncSetUp(self):
        self.ami = FakeAmi()
        await self.ami.start()
        self.addAsyncCleanup(self.ami.close)
        self.published = []

        from smelite.history import KeyTracker
        self.tracker = KeyTracker()
        self.release = asyncio.Event()
        self.release.set()

        async def publish(finished, changed, now):
            await self.release.wait()
            self.published.extend(finished)

        self.listener = KeyListener(KeyEvents(self.tracker, [RIDGE, MESA]), [(self.ami.login(), [RIDGE, MESA])],
                                    publish, retry_after=0.05, idle_ping=0.05)
        self.listener.start()
        self.addAsyncCleanup(self.listener.close)
        await until(lambda: self.tracker.listened == {RIDGE, MESA})

    async def test_it_logs_in_with_events_on_and_turns_pushed_pairs_into_key_ups(self):
        self.assertEqual(self.ami.logins[0]["events"], "call")
        self.assertEqual(self.ami.logins[0]["username"], "ro")
        await self.ami.push(frame("RPT_TXKEYED", RIDGE, 1), frame("RPT_RXKEYED", MESA, 1),
                            frame("RPT_RXKEYED", MESA, 0), frame("RPT_TXKEYED", RIDGE, 0))
        await until(lambda: self.published)
        [keyup] = self.published
        self.assertEqual((keyup.node, keyup.source), (MESA, "local"))
        self.assertGreaterEqual(keyup.ended, keyup.started)

    async def test_events_are_applied_as_they_are_read_while_a_publish_is_slow(self):
        self.release.clear()
        await self.ami.push(frame("RPT_RXKEYED", RIDGE, 1))
        await until(lambda: (RIDGE, "local") in self.tracker.open)
        await self.ami.push(frame("RPT_RXKEYED", RIDGE, 0))
        # The 0 is stamped and applied while the 1's publish is still held up.
        await until(lambda: self.listener.events.pending() is not None or (RIDGE, "local") not in self.tracker.open)
        self.assertEqual(self.published, [])
        self.release.set()
        await until(lambda: self.published)
        self.assertEqual([keyup.node for keyup in self.published], [RIDGE])

    async def test_a_quiet_session_pings_and_stays_up(self):
        await until(lambda: self.ami.pings >= 3)
        self.assertEqual(len(self.ami.logins), 1)
        self.assertEqual(self.tracker.listened, {RIDGE, MESA})

    async def test_a_dropped_session_hands_over_and_reconnects(self):
        await self.ami.push(frame("RPT_RXKEYED", RIDGE, 1))
        await until(lambda: (RIDGE, "local") in self.tracker.open)
        with self.assertLogs("smelite.keyevents", "WARNING"):
            self.ami.drop()
            await until(lambda: not self.tracker.listened)
        self.assertFalse(self.tracker.open[(RIDGE, "local")].events)
        await until(lambda: len(self.ami.logins) == 2 and self.tracker.listened == {RIDGE, MESA})


class HeardAppTests(AioHTTPTestCase):
    """The HTTP app shows a key-up a fake AMI pushed, in Last heard."""

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ami = FakeAmi()
        await self.ami.start()
        self.history = HistoryStore(Path(self.tmp.name) / "history.db")
        settings = Settings(nodes=[
            NodeConfig(node=HUB, host="127.0.0.1", port=1, user="ro", password="x", network=NodeInfo(role="hub")),
            NodeConfig(node=RIDGE, host="127.0.0.1", port=self.ami.port, user="ro", password="x", label="Ridge Hill",
                       network=NodeInfo(role="repeater")),
        ])
        self.engine = Engine(settings, auth=None, directory=SimpleNamespace(rows={}), history=self.history)
        app = web.Application()
        app["engine"] = self.engine
        app.router.add_get("/api/heard", heard)
        return app

    async def asyncTearDown(self):
        await self.engine.key_listener.close()
        await super().asyncTearDown()
        await self.ami.close()
        self.history.close()
        self.tmp.cleanup()

    async def test_a_pushed_pair_shows_in_last_heard_as_a_kerchunk(self):
        self.engine.key_listener.start()
        # The listener logs in once the poll's own login has answered.
        await self.engine._record({"node": RIDGE, "online": True, "rx_keyed": False, "conns": []})
        await until(lambda: RIDGE in self.engine.keys.listened)
        await self.ami.push(frame("RPT_RXKEYED", RIDGE, 1), frame("RPT_RXKEYED", RIDGE, 0))

        async def heard_rows():
            response = await self.client.get(f"/api/heard?nodes={RIDGE}")
            return (await response.json())["items"]

        rows = []
        async with asyncio.timeout(5):
            while not rows:
                rows = await heard_rows()
                await asyncio.sleep(0.02)
        [row] = rows
        self.assertEqual((row["node"], row["source"], row["kerchunk"]), (RIDGE, "local", True))


class SettingsTests(unittest.TestCase):
    def load(self, nodes_ini):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "nodes.ini").write_text(textwrap.dedent(nodes_ini))
            (root / "smelite.ini").write_text("[nodes]\nfile = nodes.ini\n")
            return load_settings(root / "smelite.ini")

    def test_key_events_is_on_unless_set_to_no_in_the_stanza_or_a_multinode_section(self):
        settings = self.load("""
            [1990]
            host = a
            role = repeater
            multinodes = 1991,1992
            [1991]
            role = repeater
            key_events = no
            [1992]
            role = repeater
            [1996]
            host = b
            role = repeater
            key_events = no
        """)
        self.assertEqual({number: settings.node_info(number).key_events for number in ("1990", "1991", "1992", "1996")},
                         {"1990": True, "1991": False, "1992": True, "1996": False})

    def test_an_unknown_value_keeps_the_default_with_a_warning(self):
        with self.assertLogs("smelite", "WARNING"):
            settings = self.load("""
                [1990]
                host = a
                role = repeater
                key_events = maybe
            """)
        self.assertTrue(settings.node_info("1990").key_events)


HUB_DEMO = Path(__file__).resolve().parent.parent / "config" / "hub-demo" / "smelite.ini"


class DemoTests(unittest.IsolatedAsyncioTestCase):
    """The hub demo's repeaters send key events from the traffic script, a short tap included."""

    def test_rf_bursts_send_rx_and_tx_ids_send_tx_only_and_the_tap_rx_only(self):
        cycle = NOON - NOON % demo_network.TRAFFIC_CYCLE
        found = demo_network.key_events(frozenset({RIDGE, "1992"}), cycle, cycle + demo_network.TRAFFIC_CYCLE)
        rx = [(round(when - cycle, 2), number, value) for when, number, event, value in found if event == "RPT_RXKEYED"]
        self.assertEqual(rx, [(2, RIDGE, 1), (7, RIDGE, 0), (20, RIDGE, 1), (20.05, RIDGE, 0),
                              (40, "1992", 1), (44, "1992", 0)])
        canyon_id = [event for when, number, event, _value in found if number == "1992" and 26 <= when - cycle < 30]
        self.assertEqual(canyon_id, ["RPT_TXKEYED", "RPT_TXKEYED"])

    async def test_the_hub_demo_listens_to_its_repeaters_and_the_tap_is_a_kerchunk(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = HistoryStore(Path(tmp) / "history.db")
            try:
                engine = Engine(load_settings(HUB_DEMO), auth=None, directory=SimpleNamespace(rows={}), history=history)
                self.assertEqual(sorted(number for _login, nodes in engine.key_listener.hosts for number in nodes),
                                 ["1990", "1991", "1992", "1996"])
                cycle = NOON - NOON % demo_network.TRAFFIC_CYCLE
                await engine.key_listener.up([RIDGE], cycle)
                for when, number, event, value in demo_network.key_events(frozenset({RIDGE}), cycle, cycle + 30):
                    await engine.key_listener.receive(
                        parse_message(demo_network.event_frame(number, event, value)), when)
                await engine.key_listener.settle(cycle + 30)
                rows = engine.heard([RIDGE], 10)["items"]
                self.assertEqual([(round(row["started"] - cycle, 1), row["kerchunk"]) for row in rows],
                                 [(20.0, True), (2.0, False)])
            finally:
                history.close()

    async def test_the_hub_demo_sessions_come_up_once_their_polls_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = HistoryStore(Path(tmp) / "history.db")
            engine = Engine(load_settings(HUB_DEMO), auth=None, directory=SimpleNamespace(rows={}), history=history)
            engine.key_listener.start()
            try:
                await engine._poll_group(["1990", "1991", "1992", "1996"], set())
                await until(lambda: engine.keys.listened == {"1990", "1991", "1992", "1996"})
            finally:
                await engine.key_listener.close()
                history.close()

    def test_the_stock_demo_opens_no_sessions(self):
        # As __main__ fills in the stock demo's nodes.
        settings = Settings(demo=True, nodes=[node("1998", host="demo"), node("1999", host="demo")])
        engine = Engine(settings, auth=None, directory=SimpleNamespace(rows={}))
        self.assertEqual(engine.key_listener.hosts, [])
