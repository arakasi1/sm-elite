"""Air time from app_rpt's TxTimeToday (NodeStat), read per repeater: parsing, resets, fallback, isolation."""

import asyncio
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from smelite import ami, demo_network
from smelite.airtime import TxCounters, parse_nodestat
from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.history import HistoryStore
from smelite.monitor import Engine
from smelite.totals import DailyTotals, TotalsStore

DENVER = ZoneInfo("America/Denver")
HUB, RIDGE, MESA = "1993", "1990", "1991"


def at(text):
    """A Denver wall-clock time as epoch seconds."""
    return datetime.fromisoformat(text).replace(tzinfo=DENVER).timestamp()


NOON = at("2026-12-09T12:00:00")


def nodestat(today="00:00:43:900", since="00:00:43:900", **extra):
    """A NodeStat reply as app_rpt sends it, with the counter lines given."""
    lines = {
        "Response": "Success",
        "IsRemoteBase": "NO",
        "SignalOnInput": "NO",
        "TransmitterKeyed": "NO",
        "KerchunksToday": "6",
        "KeyupsToday": "8",
        "TxTimeToday": today,
        "TxTimeSinceSystemInitialization": since,
        "NodesCurrentlyConnectedToUs": "1993",
        **extra,
    }
    return "".join(f"{key}: {value}\r\n" for key, value in lines.items() if value is not None) + "\r\n"


class ParseTests(unittest.TestCase):
    def test_tx_time_today_and_since_start_in_seconds(self):
        self.assertEqual(parse_nodestat(nodestat("00:00:43:900", "26:01:02:900")), TxCounters(43.9, 93662.9))

    def test_the_milliseconds_field_has_one_to_three_digits(self):
        # app_rpt prints the milliseconds with %02d: "05" is 5 ms, "5" is 5 ms, "900" is 900 ms.
        for text, seconds in (("00:21:58:05", 1318.005), ("00:00:01:5", 1.005), ("00:00:01:900", 1.9)):
            self.assertAlmostEqual(parse_nodestat(nodestat(text, text)).today, seconds)

    def test_lines_are_found_by_key_in_any_order(self):
        reply = "TxTimeSinceSystemInitialization: 01:00:00:000\nKeyupsToday: 3\nTxTimeToday: 00:00:10:0\n\n"
        self.assertEqual(parse_nodestat(reply), TxCounters(10.0, 3600.0))

    def test_refused_missing_or_garbled_replies_give_nothing(self):
        for reply in (
            "Response: Error\r\nMessage: Permission denied\r\n\r\n",
            "Response: Error\r\nMessage: RptStatus unknown or missing node\r\n\r\n",
            nodestat(today=None),
            nodestat(since=None),
            nodestat(today="soon"),
            nodestat(today="00:00:43"),
            nodestat(today="00:61:00:000"),
            nodestat(today="00:00:01:1000"),
            "",
            "\x00\xff garbage",
        ):
            self.assertIsNone(parse_nodestat(reply), reply)


class AirTimeCase(unittest.TestCase):
    """Daily totals with Ridge Hill's TX time read from app_rpt; Mesa Peak is a node that isn't."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "totals.db"
        self.store = TotalsStore(self.path)
        self.totals = self.make()

    def make(self, air_nodes=(RIDGE,)):
        return DailyTotals(self.store, [HUB, RIDGE, MESA], [HUB], DENVER, kerchunk_seconds=1.5, air_nodes=air_nodes)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def read(self, when, today, since=None, totals=None):
        (totals or self.totals).observe_air(RIDGE, TxCounters(today, today if since is None else since), when)

    def poll(self, when, keyed, node=RIDGE):
        self.totals.observe_tx({"node": node, "online": True, "tx_keyed": keyed}, when)

    def tx(self, when, node=RIDGE, totals=None):
        totals = totals or self.totals
        totals.flush(when)
        return totals.today(when)["nodes"][node]["tx_seconds"]


class AirTimeTests(AirTimeCase):
    def test_the_change_between_reads_is_counted_from_the_second_read(self):
        # What app_rpt counted before the first read was already counted by polling.
        self.read(NOON, 600.0)
        self.assertEqual(self.tx(NOON + 1), 0)
        self.read(NOON + 5, 603.5)
        self.read(NOON + 10, 603.5)
        self.read(NOON + 15, 610.0)
        self.assertEqual(self.tx(NOON + 16), 10.0)

    def test_polled_tx_time_stops_while_app_rpt_counts_it(self):
        self.read(NOON, 100.0)
        for offset in range(5):
            self.poll(NOON + offset, True)
            self.poll(NOON + offset, True, node=MESA)
        self.read(NOON + 5, 102.0)
        self.assertEqual(self.tx(NOON + 6), 2.0)
        self.assertEqual(self.tx(NOON + 6, MESA), 4.0)

    def test_a_lower_reading_after_an_asterisk_restart_counts_from_zero(self):
        self.read(NOON, 500.0, since=9000.0)
        self.read(NOON + 5, 504.0, since=9004.0)
        self.read(NOON + 10, 3.0, since=3.0)
        self.read(NOON + 15, 5.0, since=5.0)
        self.assertEqual(self.tx(NOON + 16), 9.0)

    def test_the_nodes_midnight_reset_counts_the_new_day_from_zero(self):
        midnight = at("2026-12-10T00:00:00")
        self.read(midnight - 6, 3600.0, since=9000.0)
        self.read(midnight - 1, 3601.0, since=9001.0)
        self.read(midnight + 4, 2.0, since=9004.0)
        self.read(midnight + 9, 4.0, since=9006.0)
        self.assertEqual(self.tx(midnight - 1), 1.0)
        self.assertEqual(self.tx(midnight + 10), 4.0)

    def test_reads_across_midnight_before_the_node_resets_are_not_counted_twice(self):
        # The node's clock is a little behind (or its zone isn't [history] timezone): our day
        # turns before its counter does, so the reading after our midnight is still yesterday's.
        midnight = at("2026-12-10T00:00:00")
        self.read(midnight - 3, 3600.0, since=9000.0)
        self.read(midnight + 2, 3601.0, since=9001.0)
        self.read(midnight + 7, 1.0, since=9002.0)
        self.read(midnight + 12, 3.0, since=9004.0)
        self.assertEqual(self.tx(midnight + 13), 4.0)

    def test_a_restart_of_sm_elite_neither_loses_nor_repeats_tx_time(self):
        self.read(NOON, 100.0)
        self.read(NOON + 5, 110.0)
        self.totals.flush(NOON + 6)
        self.read(NOON + 10, 115.0)  # read but never saved: SM-Elite stopped hard
        restarted = self.make()
        self.read(NOON + 300, 180.0, totals=restarted)
        self.assertEqual(self.tx(NOON + 301, totals=restarted), 80.0)

    def test_a_reset_while_sm_elite_was_down_counts_from_zero_even_when_higher(self):
        # Down overnight: the node reset at its midnight and has since passed yesterday's reading.
        self.read(at("2026-12-09T22:00:00"), 300.0, since=9000.0)
        self.totals.flush(at("2026-12-09T22:00:01"))
        restarted = self.make()
        self.read(at("2026-12-10T09:00:00"), 400.0, since=9400.0, totals=restarted)
        self.assertEqual(self.tx(at("2026-12-10T09:00:01"), totals=restarted), 400.0)

    def test_an_asterisk_restart_while_sm_elite_was_down_counts_from_zero_even_when_higher(self):
        self.read(NOON, 300.0, since=9000.0)
        self.totals.flush(NOON + 1)
        restarted = self.make()
        self.read(NOON + 3600, 400.0, since=400.0, totals=restarted)
        self.assertEqual(self.tx(NOON + 3601, totals=restarted), 400.0)

    def test_a_node_that_stops_answering_goes_back_to_polled_tx_time(self):
        self.read(NOON, 100.0)
        self.read(NOON + 5, 102.0)
        self.totals.observe_air(RIDGE, None, NOON + 10)
        self.poll(NOON + 11, True)
        self.poll(NOON + 12, True)
        self.assertEqual(self.tx(NOON + 13), 3.0)
        # Its reading is forgotten, so a restart doesn't count from it either.
        restarted = self.make()
        self.read(NOON + 20, 150.0, totals=restarted)
        self.assertEqual(self.tx(NOON + 21, totals=restarted), 3.0)
        self.read(NOON + 25, 151.0, totals=restarted)
        self.assertEqual(self.tx(NOON + 26, totals=restarted), 4.0)

    def test_a_stored_reading_for_a_node_no_longer_read_is_ignored(self):
        self.read(NOON, 100.0)
        self.totals.flush(NOON + 1)
        polled = self.make(air_nodes=())
        polled.observe_tx({"node": RIDGE, "online": True, "tx_keyed": True}, NOON + 2)
        polled.observe_tx({"node": RIDGE, "online": True, "tx_keyed": True}, NOON + 4)
        self.assertEqual(self.tx(NOON + 5, totals=polled), 2.0)

    def test_tx_time_survives_a_rebuild_and_a_restore_counts_from_the_restored_reading(self):
        self.read(NOON, 100.0)
        self.read(NOON + 5, 110.0)
        self.totals.flush(NOON + 6)
        saved = Path(self.tmp.name) / "saved.db"
        self.store.backup_to(saved)
        self.read(NOON + 60, 150.0)
        self.totals.flush(NOON + 61)
        self.read(NOON + 65, 160.0)  # not saved yet when the backup is restored
        self.store.restore_from(saved)
        self.totals.rebuild(HistoryStub(), NOON + 70)
        self.assertEqual(self.tx(NOON + 71), 10.0)
        self.read(NOON + 75, 170.0)
        self.assertEqual(self.tx(NOON + 76), 70.0)


class SettingsTests(unittest.TestCase):
    def load(self, history):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text(f"[server]\ndemo = yes\n[history]\n{history}\n")
            return load_settings(path)

    def test_app_rpt_is_read_every_5_seconds_unless_set(self):
        self.assertEqual(Settings().nodestat_seconds, 5.0)
        self.assertEqual(self.load("enabled = yes").nodestat_seconds, 5.0)
        self.assertEqual(self.load("nodestat_seconds = 30").nodestat_seconds, 30.0)

    def test_an_unusable_cadence_keeps_the_default(self):
        for value in ("0", "-5", "nan", "inf", "soon"):
            with self.assertLogs("smelite", "WARNING"):
                self.assertEqual(self.load(f"nodestat_seconds = {value}").nodestat_seconds, 5.0, value)


XSTAT = "Response: Success\r\nVar: RPT_RXKEYED=0\r\nVar: RPT_TXKEYED=1\r\n\r\n"
SAWSTAT = "Response: Success\r\n\r\n"


class FakeAmi(ami.AmiClient):
    """A logged-in AMI session that answers status requests and records every request sent on it.

    A NodeStat answer that is an ``asyncio.Event`` is a reply that never comes: the request
    waits for it and gives up after its timeout, as the real client does.
    """

    def __init__(self, sent, nodestat):
        super().__init__(mock.Mock(), mock.Mock())
        self.sent = sent
        self.mine = []
        self.nodestat = nodestat

    async def request(self, lines, timeout=8.0):
        fields = dict(line.split(": ", 1) for line in lines)
        self.sent.append(fields)
        self.mine.append(fields)
        which = fields.get("COMMAND")
        if which == "NodeStat":
            answer = self.nodestat(fields["NODE"])
            if isinstance(answer, asyncio.Event):
                try:
                    await asyncio.wait_for(answer.wait(), timeout)
                except TimeoutError as exc:
                    self.alive = False
                    raise ami.AmiError("AMI connection dropped") from exc
            return answer
        if which == "XStat":
            return XSTAT
        if which == "SawStat":
            return SAWSTAT
        return "Response: Follows\r\nOutput: System uptime: 100\r\n\r\n"

    async def close(self):
        self.alive = False


def node(number, role="", **info):
    return NodeConfig(node=number, host=f"host-{number}", port=5038, user="ro", password="x",
                      network=NodeInfo(role=role, **info))


class EngineTests(unittest.IsolatedAsyncioTestCase):
    """The engine reads NodeStat from repeaters only, every nodestat_seconds, and never lets it break a poll."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.history = HistoryStore(root / "history.db")
        self.store = TotalsStore(root / "totals.db")
        self.sent = []
        self.answers = []
        # Every AMI connection, the poll's or the NodeStat reader's, is a FakeAmi for the whole test.
        connect = mock.AsyncMock(side_effect=lambda *args, **kwargs: FakeAmi(self.sent, self.answer))
        patcher = mock.patch.object(ami.AmiClient, "connect", connect)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        self.history.close()
        self.store.close()
        self.tmp.cleanup()

    def engine(self, nodes):
        settings = Settings(timezone="America/Denver", nodes=nodes)
        return Engine(settings, auth=None, directory=SimpleNamespace(rows={}), history=self.history, totals=self.store)

    def answer(self, number):
        """The next scripted NodeStat answer: a reply, or an exception to raise."""
        item = self.answers.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def poll(self, engine, when, *numbers, settle=True):
        """Poll each node at ``when``; with ``settle``, also wait for the NodeStat reads it started."""
        with mock.patch("smelite.monitor.time.time", return_value=when):
            for number in numbers:
                await engine._poll_group_guarded([number], set())
            if settle and engine.air_time is not None:
                await engine.air_time.settled()

    async def flush(self, engine, when):
        with mock.patch("smelite.monitor.time.time", return_value=when):
            await engine._flush_totals(force=True)
        return engine.daily.today(when)["nodes"]

    def nodestats(self):
        return [fields["NODE"] for fields in self.sent if fields.get("COMMAND") == "NodeStat"]

    def roles(self):
        return [node(HUB, "hub"), node(RIDGE, "repeater")]

    async def test_repeaters_are_read_every_nodestat_seconds_and_hubs_never(self):
        engine = self.engine(self.roles())
        self.answers = [nodestat("00:10:00:000"), nodestat("00:10:03:500")]
        for offset in (0, 1, 4.9, 5):
            await self.poll(engine, NOON + offset, HUB, RIDGE)
        self.assertEqual(self.nodestats(), [RIDGE, RIDGE])
        self.assertEqual((await self.flush(engine, NOON + 6))[RIDGE]["tx_seconds"], 3.5)

    async def test_the_cadence_is_a_setting(self):
        engine = self.engine(self.roles())
        engine.settings.nodestat_seconds = 30
        self.answers = [nodestat(), nodestat()]
        for offset in (0, 5, 10, 29, 30):
            await self.poll(engine, NOON + offset, RIDGE)
        self.assertEqual(self.nodestats(), [RIDGE, RIDGE])

    async def test_a_site_without_roles_never_asks_and_counts_tx_time_as_before(self):
        engine = self.engine([node("1998"), node("1999")])
        for offset in range(0, 20, 2):
            await self.poll(engine, NOON + offset, "1998", "1999")
        self.assertTrue(any(fields.get("COMMAND") == "XStat" for fields in self.sent))
        self.assertEqual(self.nodestats(), [])
        self.assertEqual(engine.air_time.pool._clients, {})
        self.assertEqual((await self.flush(engine, NOON + 20))["1999"]["tx_seconds"], 18.0)

    async def test_nothing_is_read_while_last_heard_is_off(self):
        engine = self.engine(self.roles())
        engine.settings.history_enabled = False
        for offset in (0, 5, 10):
            await self.poll(engine, NOON + offset, RIDGE)
        self.assertEqual(self.nodestats(), [])

    async def test_a_refused_garbled_or_failed_read_leaves_the_poll_alone(self):
        failures = {
            "refused": "Response: Error\r\nMessage: Permission denied\r\n\r\n",
            "garbled": "Response: Success\r\nTxTimeToday: later\r\n\r\n",
            "dropped": ami.AmiError("AMI connection dropped"),
            "broken": RuntimeError("boom"),
        }
        for name, failure in failures.items():
            with self.subTest(name):
                self.store.save_air({}, {}, [RIDGE])
                self.sent = []
                engine = self.engine(self.roles())
                # A dropped connection is tried once more on a fresh one, which drops too.
                again = [failure] if isinstance(failure, ami.AmiError) else []
                self.answers = [nodestat("00:10:00:000"), nodestat("00:10:02:000"), failure, *again]
                await self.poll(engine, NOON, RIDGE)
                await self.poll(engine, NOON + 5, RIDGE)
                with self.assertNoLogs("smelite", "ERROR"):
                    await self.poll(engine, NOON + 10, RIDGE)
                self.assertTrue(engine.hub.snapshots[RIDGE]["online"])
                self.assertEqual(engine._held, {})
                self.assertEqual(engine.pool._down, {})
                # The poll after it still reads the node, and polling measures TX time again.
                await self.poll(engine, NOON + 11, RIDGE)
                await self.poll(engine, NOON + 12, RIDGE)
                self.assertTrue(engine.hub.snapshots[RIDGE]["online"])
                self.assertEqual(self.sent[-1].get("COMMAND"), "SawStat")
                # 2 s from app_rpt before the failure, then 2 s of polls (11 and 12 s) keyed.
                self.assertEqual((await self.flush(engine, NOON + 13))[RIDGE]["tx_seconds"], 4.0)
                self.store._db.execute("DELETE FROM daily")
                self.store._db.commit()

    async def test_a_read_that_times_out_never_holds_up_or_closes_the_poll(self):
        engine = self.engine(self.roles())
        hang = asyncio.Event()
        # The read that times out is tried once more on a fresh connection, which times out too.
        self.answers = [nodestat("00:10:00:000"), hang, hang]
        with mock.patch("smelite.airtime.NODESTAT_TIMEOUT", 0.05):
            await self.poll(engine, NOON, RIDGE)
            [polled] = engine.pool._clients.values()
            # The read due at 5 s gets no reply; the poll goes on without it, and doesn't start another.
            await self.poll(engine, NOON + 5, RIDGE, settle=False)
            self.assertIn(RIDGE, engine.air_time.reading)
            await self.poll(engine, NOON + 10, RIDGE, settle=False)
            with self.assertLogs("smelite", "WARNING"):
                await engine.air_time.settled()
        self.assertEqual(self.nodestats(), [RIDGE, RIDGE, RIDGE])
        self.assertFalse(hang.is_set())
        # NodeStat never went out on the poll's connection, which is still the same one, open.
        self.assertEqual([fields.get("COMMAND") for fields in polled.mine if fields.get("COMMAND") == "NodeStat"], [])
        self.assertEqual(list(engine.pool._clients.values()), [polled])
        self.assertTrue(polled.alive)
        self.assertEqual(engine.pool._down, {})
        self.assertEqual(engine._held, {})
        # Polling measures TX time again: 1 s keyed between each of 10, 11 and 12 s.
        await self.poll(engine, NOON + 11, RIDGE)
        await self.poll(engine, NOON + 12, RIDGE)
        self.assertEqual(self.nodestats(), [RIDGE, RIDGE, RIDGE])
        self.assertEqual((await self.flush(engine, NOON + 13))[RIDGE]["tx_seconds"], 2.0)
        await engine.air_time.close()


    async def test_a_connection_that_died_with_asterisk_is_replaced_without_losing_a_read(self):
        # Asterisk restarted between reads: the reader's old connection is dead, a new one answers.
        engine = self.engine(self.roles())
        self.answers = [nodestat("00:10:00:000"), ami.AmiError("AMI closed the connection"), nodestat("00:00:03:500")]
        await self.poll(engine, NOON, RIDGE)
        with self.assertNoLogs("smelite", "WARNING"):
            await self.poll(engine, NOON + 5, RIDGE)
        self.assertEqual(self.nodestats(), [RIDGE, RIDGE, RIDGE])
        # The lower count after the restart is added from 0.
        self.assertEqual((await self.flush(engine, NOON + 6))[RIDGE]["tx_seconds"], 3.5)
        await engine.air_time.close()


HUB_DEMO = Path(__file__).resolve().parent.parent / "config" / "hub-demo" / "smelite.ini"


class DemoTests(unittest.IsolatedAsyncioTestCase):
    """The hub demo's repeaters answer NodeStat with TX time that follows the traffic script."""

    def counters(self, node, when):
        return parse_nodestat(demo_network.nodestat(node, when, DENVER))

    def test_every_repeater_answers_and_the_count_only_grows_through_the_day(self):
        settings = load_settings(HUB_DEMO)
        repeaters = [cfg.node for cfg in settings.nodes if cfg.network.role == "repeater"]
        self.assertEqual(sorted(repeaters), ["1990", "1991", "1992", "1996"])
        start = at("2026-12-09T15:00:00")
        for repeater in repeaters:
            readings = [self.counters(repeater, start + step / 2) for step in range(2 * 180 + 1)]
            self.assertTrue(all(later.today >= earlier.today and later.since_start >= earlier.since_start
                                for earlier, later in zip(readings, readings[1:])), repeater)
            self.assertGreater(readings[-1].today - readings[0].today, 0, repeater)
            self.assertGreaterEqual(readings[-1].since_start, readings[-1].today)

    def test_today_resets_at_midnight_and_since_start_does_not(self):
        midnight = at("2026-12-10T00:00:00")
        before, after = self.counters("1990", midnight - 1), self.counters("1990", midnight + 1)
        self.assertGreater(before.today, 3600)
        self.assertLess(after.today, 2)
        self.assertGreaterEqual(after.since_start, before.since_start)

    def test_other_nodes_are_unknown(self):
        self.assertIsNone(parse_nodestat(demo_network.nodestat("1998", NOON, DENVER)))

    async def test_the_hub_demo_counts_air_time_from_it_and_the_stock_demo_never_asks(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TotalsStore(Path(tmp) / "totals.db")
            history = HistoryStore(Path(tmp) / "history.db")
            try:
                engine = Engine(load_settings(HUB_DEMO), auth=None, directory=SimpleNamespace(rows={}),
                                history=history, totals=store)
                for offset in (0, 60):
                    with mock.patch("smelite.monitor.time.time", return_value=NOON + offset):
                        await engine._poll_group(["1990"], set())
                        await engine.air_time.settled()
                self.assertIn("1990", engine.daily._readings)
                with mock.patch("smelite.monitor.time.time", return_value=NOON + 61):
                    await engine._flush_totals(force=True)
                tx = engine.daily.today(NOON + 61)["nodes"]["1990"]["tx_seconds"]
                expected = self.counters("1990", NOON + 60).today - self.counters("1990", NOON).today
                self.assertAlmostEqual(tx, expected, places=1)
                self.assertGreater(tx, 0)

                stock = Engine(Settings(demo=True), auth=None, directory=SimpleNamespace(rows={}),
                               history=history, totals=store)
                with mock.patch("smelite.monitor.demo.demo_network.nodestat") as asked:
                    for offset in (0, 60):
                        with mock.patch("smelite.monitor.time.time", return_value=NOON + offset):
                            await stock._poll_group(["1998", "1999"], set())
                            self.assertEqual(stock.air_time.reading, {})
                asked.assert_not_called()
            finally:
                store.close()
                history.close()


class HistoryStub:
    def between(self, nodes, start, end):
        return []


if __name__ == "__main__":
    unittest.main()
