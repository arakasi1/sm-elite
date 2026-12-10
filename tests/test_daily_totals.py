"""Daily totals: per-node and per-hub counts by day, kept forever and rebuilt at startup."""

import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.history import HistoryStore, Keyup
from smelite.monitor import Engine
from smelite.server import totals as totals_api
from smelite.totals import DailyTotals, TotalsStore, day_bounds, day_of, zone

DENVER = ZoneInfo("America/Denver")
HUB, RIDGE, MESA = "1993", "1990", "1991"
OUTSIDE, VISITOR = "1981", "1982"


def at(text):
    """A Denver wall-clock time as epoch seconds."""
    return datetime.fromisoformat(text).replace(tzinfo=DENVER).timestamp()


def row(node, source, started, seconds, desc=""):
    return Keyup(node=node, source=source, desc=desc, started=started, ended=started + seconds).as_dict()


class DayTests(unittest.TestCase):
    def test_days_follow_the_zone_not_utc(self):
        self.assertEqual(day_of(at("2026-12-09T23:59:00"), DENVER), "2026-12-09")
        self.assertEqual(day_of(at("2026-12-10T00:00:00"), DENVER), "2026-12-10")
        # 23:30 in Denver is already the next day in UTC.
        self.assertEqual(day_of(at("2026-12-09T23:30:00"), ZoneInfo("UTC")), "2026-12-10")

    def test_dst_days_are_23_and_25_hours(self):
        start, end = day_bounds("2026-03-08", DENVER)
        self.assertEqual(end - start, 23 * 3600)
        start, end = day_bounds("2026-11-01", DENVER)
        self.assertEqual(end - start, 25 * 3600)
        self.assertEqual(day_of(at("2026-11-01T23:30:00"), DENVER), "2026-11-01")

    def test_blank_zone_is_the_system_zone_and_a_bad_name_is_refused(self):
        self.assertIsNone(zone(""))
        self.assertEqual(day_of(datetime(2026, 12, 9, 12).timestamp(), None), "2026-12-09")
        start, _end = day_bounds("2026-12-09", None)
        self.assertEqual(start, datetime(2026, 12, 9).timestamp())
        with self.assertRaises(ValueError):
            zone("Mars/Olympus")


class TotalsCase(unittest.TestCase):
    watched = [HUB, RIDGE, MESA]
    hubs = [HUB]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TotalsStore(Path(self.tmp.name) / "totals.db")
        self.totals = self.make()

    def make(self):
        return DailyTotals(self.store, self.watched, self.hubs, DENVER, kerchunk_seconds=1.5)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def today(self, now, node):
        return self.totals.today(now)["nodes"].get(node, {})


class CountTests(TotalsCase):
    def test_repeater_key_ups_kerchunks_and_talk_accumulate(self):
        noon = at("2026-12-09T12:00:00")
        self.totals.count([row(RIDGE, "local", noon, 6.0)], [])
        self.totals.count([row(RIDGE, "local", noon + 60, 1.0), row(HUB, RIDGE, noon + 60, 1.0)], [])
        self.assertEqual(self.today(noon + 90, RIDGE), {"keyups": 2, "kerchunks": 1, "talk_seconds": 7.0, "tx_seconds": 0})
        # A link key-up is not the node's own talk.
        self.assertEqual(self.today(noon + 90, HUB)["keyups"], 0)

    def test_with_roles_only_repeaters_count_kerchunks(self):
        noon = at("2026-12-09T12:00:00")
        self.totals = DailyTotals(self.store, self.watched, self.hubs, DENVER, kerchunk_seconds=1.5, repeaters=[RIDGE, MESA])
        self.totals.count([row(RIDGE, "local", noon, 1.0), row(HUB, "local", noon + 60, 1.0)], [])
        self.assertEqual(self.today(noon + 90, RIDGE)["kerchunks"], 1)
        self.assertEqual((self.today(noon + 90, HUB)["keyups"], self.today(noon + 90, HUB)["kerchunks"]), (1, 0))

    def test_without_roles_any_nodes_short_key_up_is_a_kerchunk(self):
        noon = at("2026-12-09T12:00:00")
        self.totals = DailyTotals(self.store, ["1998", "1999"], [], DENVER, kerchunk_seconds=1.5)
        self.totals.count([row("1999", "local", noon, 1.0)], [])
        self.assertEqual(self.today(noon + 90, "1999")["kerchunks"], 1)

    def test_hubs_count_transmissions_talk_and_distinct_outside_talkers(self):
        noon = at("2026-12-09T12:00:00")
        rf = {**row(RIDGE, "local", noon, 4.0), "hubs": [HUB]}
        talker = {**row(HUB, OUTSIDE, noon + 30, 10.0), "hubs": [HUB]}
        again = {**row(HUB, OUTSIDE, noon + 60, 2.0), "hubs": [HUB]}
        other = {**row(HUB, VISITOR, noon + 90, 3.0), "hubs": [HUB]}
        # A transmission no hub heard directly counts for no hub.
        alone = {**row(MESA, "local", noon + 120, 5.0), "hubs": []}
        for item in (rf, talker, again, other, alone):
            self.totals.count([], [item])
        hub = self.today(noon + 200, HUB)
        self.assertEqual(
            (hub["transmissions"], hub["transmission_seconds"], hub["outside_talkers"]), (4, 19.0, 2)
        )
        self.assertNotIn("transmissions", self.today(noon + 200, RIDGE))

    def test_a_key_up_spanning_midnight_counts_on_the_day_it_started(self):
        late = at("2026-12-09T23:59:50")
        self.totals.count([row(RIDGE, "local", late, 30.0)], [{**row(HUB, OUTSIDE, late, 30.0), "hubs": [HUB]}])
        after = at("2026-12-10T00:00:30")
        self.assertEqual(self.today(after, RIDGE)["keyups"], 0)
        self.assertEqual(self.today(after, HUB)["transmissions"], 0)
        yesterday = self.totals.today(at("2026-12-09T23:59:59"))["nodes"]
        self.assertEqual((yesterday[RIDGE]["keyups"], yesterday[RIDGE]["talk_seconds"]), (1, 30.0))
        self.assertEqual((yesterday[HUB]["transmissions"], yesterday[HUB]["outside_talkers"]), (1, 1))


class TransmitterTests(TotalsCase):
    def poll(self, when, keyed, online=True, node=RIDGE):
        self.totals.observe_tx({"node": node, "online": online, "tx_keyed": keyed}, when)

    def test_tx_time_is_measured_between_polls_and_saved_on_flush(self):
        noon = at("2026-12-09T12:00:00")
        for offset, keyed in ((0, False), (1, True), (2, True), (3, True), (4, False), (5, False)):
            self.poll(noon + offset, keyed)
        # Half an interval at each edge, where the transmitter changed between polls.
        self.assertEqual(self.today(noon + 6, RIDGE)["tx_seconds"], 0)
        self.totals.flush(noon + 6)
        self.assertEqual(self.today(noon + 6, RIDGE)["tx_seconds"], 3.0)

    def test_gaps_and_offline_polls_add_no_time(self):
        noon = at("2026-12-09T12:00:00")
        self.poll(noon, True)
        self.poll(noon + 60, True)  # polling stalled for a minute
        self.poll(noon + 61, True, online=False)
        self.poll(noon + 62, True)
        self.totals.flush(noon + 63)
        self.assertEqual(self.today(noon + 63, RIDGE)["tx_seconds"], 0)

    def test_tx_time_is_counted_on_the_day_it_happens(self):
        midnight = at("2026-12-10T00:00:00")
        for offset in (-2, -1, 0, 1, 2):
            self.poll(midnight + offset, True)
        self.totals.flush(midnight + 3)
        self.assertEqual(self.today(midnight - 5, RIDGE)["tx_seconds"], 2.0)
        self.assertEqual(self.today(midnight + 5, RIDGE)["tx_seconds"], 2.0)


class RebuildTests(TotalsCase):
    """A restart rebuilds today's counts from the stored Last heard rows."""

    def setUp(self):
        super().setUp()
        self.history = HistoryStore(Path(self.tmp.name) / "history.db")

    def tearDown(self):
        self.history.close()
        super().tearDown()

    def heard(self, node, source, started, seconds):
        self.history.add(Keyup(node=node, source=source, desc="", started=started, ended=started + seconds))

    def test_a_restart_rebuilds_today_and_keeps_tx_time(self):
        noon = at("2026-12-09T12:00:00")
        # Yesterday's key-up that ran past midnight, and today's traffic as each node stored it.
        self.heard(RIDGE, "local", at("2026-12-08T23:59:50"), 20.0)
        self.heard(RIDGE, "local", noon, 5.0)
        self.heard(HUB, RIDGE, noon, 5.0)
        self.heard(MESA, HUB, noon, 5.0)
        self.heard(RIDGE, "local", noon + 60, 0.8)
        self.heard(HUB, RIDGE, noon + 60, 0.8)
        self.heard(HUB, OUTSIDE, noon + 120, 12.0)
        self.heard(RIDGE, HUB, noon + 120, 12.0)
        self.totals.observe_tx({"node": RIDGE, "online": True, "tx_keyed": True}, noon)
        self.totals.observe_tx({"node": RIDGE, "online": True, "tx_keyed": True}, noon + 4)
        self.totals.flush(noon + 5)

        restarted = self.make()
        restarted.rebuild(self.history, noon + 600)
        nodes = restarted.today(noon + 600)["nodes"]
        self.assertEqual(nodes[RIDGE], {"keyups": 2, "kerchunks": 1, "talk_seconds": 5.8, "tx_seconds": 4.0})
        self.assertEqual(
            {metric: nodes[HUB][metric] for metric in ("transmissions", "transmission_seconds", "outside_talkers")},
            {"transmissions": 3, "transmission_seconds": 17.8, "outside_talkers": 1},
        )
        # The same talker again after the restart is not a second outside talker.
        restarted.count([], [{**row(HUB, OUTSIDE, noon + 700, 2.0), "hubs": [HUB]}])
        self.assertEqual(restarted.today(noon + 800)["nodes"][HUB]["outside_talkers"], 1)

    def test_rebuild_replaces_counts_already_made_today(self):
        noon = at("2026-12-09T12:00:00")
        self.heard(RIDGE, "local", noon, 5.0)
        self.totals.count([row(RIDGE, "local", noon, 5.0)], [])
        self.totals.rebuild(self.history, noon + 60)
        self.totals.rebuild(self.history, noon + 60)
        self.assertEqual(self.today(noon + 60, RIDGE)["keyups"], 1)

    def test_rebuild_leaves_other_days_alone(self):
        yesterday = at("2026-12-08T12:00:00")
        self.totals.count([row(RIDGE, "local", yesterday, 5.0)], [])
        self.totals.rebuild(self.history, at("2026-12-09T12:00:00"))
        self.assertEqual(self.today(yesterday, RIDGE)["keyups"], 1)


class RangeTests(TotalsCase):
    """Sums over a date range, by day, week (Monday to Sunday), month or year."""

    def setUp(self):
        super().setUp()
        # One RF key-up a day on Ridge Hill, from Sunday 29 November to Saturday 12 December 2026,
        # and on the hub an outside talker a day, two on 1 December.
        day = at("2026-11-29T12:00:00")
        for index in range(14):
            when = day + index * 86400
            self.totals.count([row(RIDGE, "local", when, 10.0)],
                              [{**row(HUB, OUTSIDE, when, 5.0), "hubs": [HUB]}])
        self.totals.count([], [{**row(HUB, VISITOR, at("2026-12-01T13:00:00"), 5.0), "hubs": [HUB]}])

    def test_weeks_start_on_monday_and_are_clipped_to_the_range(self):
        result = self.totals.range("2026-11-29", "2026-12-12", "week")
        spans = [(period["start"], period["end"]) for period in result["periods"]]
        self.assertEqual(spans, [("2026-11-29", "2026-11-29"), ("2026-11-30", "2026-12-06"), ("2026-12-07", "2026-12-12")])
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in result["periods"]], [1, 7, 6])
        self.assertEqual(result["total"][RIDGE]["talk_seconds"], 140.0)
        self.assertEqual([period["nodes"][HUB]["transmissions"] for period in result["periods"]], [1, 8, 6])

    def test_outside_talkers_are_the_busiest_day_never_a_sum(self):
        result = self.totals.range("2026-11-29", "2026-12-12", "month")
        self.assertEqual([period["start"] for period in result["periods"]], ["2026-11-29", "2026-12-01"])
        self.assertEqual([period["nodes"][HUB]["outside_talkers_peak"] for period in result["periods"]], [1, 2])
        self.assertNotIn("outside_talkers", result["total"][HUB])
        self.assertEqual(result["total"][HUB]["outside_talkers_peak"], 2)

    def test_days_with_nothing_are_listed_as_zero(self):
        result = self.totals.range("2026-12-13", "2026-12-14", "day", nodes=[RIDGE])
        self.assertEqual([period["start"] for period in result["periods"]], ["2026-12-13", "2026-12-14"])
        self.assertEqual(result["periods"][0]["nodes"], {RIDGE: {"keyups": 0, "kerchunks": 0, "talk_seconds": 0, "tx_seconds": 0}})

    def test_years_and_bad_ranges(self):
        result = self.totals.range("2025-06-01", "2026-12-31", "year")
        self.assertEqual([(period["start"], period["end"]) for period in result["periods"]],
                         [("2025-06-01", "2025-12-31"), ("2026-01-01", "2026-12-31")])
        self.assertEqual(result["periods"][1]["nodes"][RIDGE]["keyups"], 14)
        for first, last, by in (("2026-12-09", "2026-12-01", "day"), ("2026-12-01", "2026-12-09", "fortnight"),
                                ("2026-13-01", "2026-12-09", "day"), ("2000-01-01", "2026-12-09", "day")):
            with self.assertRaises(ValueError):
                self.totals.range(first, last, by)


class Page:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    def today(self):
        return [item["data"] for item in self.sent if item["type"] == "today"]


def network_settings():
    return Settings(demo=True, timezone="America/Denver", nodes=[
        NodeConfig(node=HUB, host="hub", port=0, user="demo", password="", label="Hub", network=NodeInfo(role="hub")),
        NodeConfig(node=RIDGE, host="ridge", port=0, user="demo", password="", label="Ridge Hill",
                   network=NodeInfo(role="repeater")),
    ])


def stock_settings():
    return Settings(demo=True, nodes=[
        NodeConfig(node=node, host="demo", port=0, user="demo", password="") for node in ("1998", "1999")
    ])


class EngineTests(unittest.IsolatedAsyncioTestCase):
    """The engine counts what Last heard records and sends today's counters to pages with roles."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.history = HistoryStore(root / "history.db")
        self.store = TotalsStore(root / "totals.db")

    async def asyncTearDown(self):
        self.history.close()
        self.store.close()
        self.tmp.cleanup()

    def engine(self, settings):
        engine = Engine(settings, auth=None, directory=None, history=self.history, totals=self.store)
        page = Page()
        engine.hub.add(page)
        engine.hub.subscribe(page, set(settings.monitored_ids()))
        return engine, page

    async def poll(self, engine, node, rx=False, tx=False, links=()):
        conns = [{"node": source, "desc": "", "ptt": keyed, "since_key": 0.0 if keyed else 1.0,
                  "since_unkey": -1 if keyed else 0.0, "state": "ESTABLISHED"} for source, keyed in links]
        await engine._record({"node": node, "online": True, "rx_keyed": rx, "tx_keyed": tx, "conns": conns})

    async def test_rf_key_up_counts_on_the_repeater_and_its_hub(self):
        engine, page = self.engine(network_settings())
        await self.poll(engine, RIDGE, rx=True, tx=True, links=[(HUB, False)])
        await self.poll(engine, HUB, links=[(RIDGE, True)])
        engine.keys.open[(RIDGE, "local")].started -= 4
        engine.daily._tx_seen[RIDGE] = (True, time.time() - 2)
        await self.poll(engine, RIDGE, tx=True, links=[(HUB, False)])
        await self.poll(engine, HUB, links=[(RIDGE, False)])
        nodes = page.today()[-1]["nodes"]
        self.assertEqual((nodes[RIDGE]["keyups"], nodes[RIDGE]["kerchunks"]), (1, 0))
        self.assertGreaterEqual(nodes[RIDGE]["talk_seconds"], 4.0)
        self.assertEqual(nodes[HUB]["transmissions"], 1)
        await engine._flush_totals(force=True)
        self.assertGreater(engine.daily.today(time.time())["nodes"][RIDGE]["tx_seconds"], 0)

        late = Page()
        engine.hub.add(late)
        engine.hub.subscribe(late, {HUB})
        await engine.hub.replay(late)
        self.assertEqual(late.today()[-1]["nodes"][RIDGE]["keyups"], 1)

    async def test_restart_rebuilds_today_from_last_heard(self):
        engine, _page = self.engine(network_settings())
        await self.poll(engine, RIDGE, rx=True)
        await self.poll(engine, RIDGE)
        self.store.replace_day(engine.daily.day(time.time()), {})
        restarted, page = self.engine(network_settings())
        await restarted.rebuild_totals()
        self.assertEqual(restarted.daily.today(time.time())["nodes"][RIDGE]["kerchunks"], 1)
        self.assertEqual(page.today()[-1]["nodes"][RIDGE]["keyups"], 1)

    async def test_pages_move_to_the_new_day_at_midnight(self):
        engine, page = self.engine(network_settings())
        with mock.patch("smelite.monitor.time.time", return_value=at("2026-12-09T23:59:00")):
            await self.poll(engine, RIDGE, rx=True)
            await self.poll(engine, RIDGE)
        self.assertEqual((page.today()[-1]["day"], page.today()[-1]["nodes"][RIDGE]["keyups"]), ("2026-12-09", 1))
        with mock.patch("smelite.monitor.time.time", return_value=at("2026-12-10T00:00:30")):
            await engine._flush_totals()
        self.assertEqual((page.today()[-1]["day"], page.today()[-1]["nodes"][RIDGE]["keyups"]), ("2026-12-10", 0))

    async def test_stock_sites_count_but_send_nothing_new(self):
        engine, page = self.engine(stock_settings())
        await self.poll(engine, "1999", rx=True)
        await self.poll(engine, "1999")
        self.assertEqual(engine.daily.today(time.time())["nodes"]["1999"]["keyups"], 1)
        self.assertNotIn("transmissions", engine.daily.today(time.time())["nodes"]["1999"])
        await engine._flush_totals(force=True)
        await engine.hub.replay(page)
        self.assertEqual(page.today(), [])

    async def test_no_counting_while_last_heard_is_off(self):
        settings = stock_settings()
        settings.history_enabled = False
        engine, _page = self.engine(settings)
        await self.poll(engine, "1999", rx=True)
        await self.poll(engine, "1999")
        self.assertEqual(engine.daily.today(time.time())["nodes"]["1999"]["keyups"], 0)


@web.middleware
async def bad_request(request, handler):
    try:
        return await handler(request)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)


class RangeApiTests(AioHTTPTestCase):
    make_settings = staticmethod(network_settings)

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.history = HistoryStore(root / "history.db")
        self.store = TotalsStore(root / "totals.db")
        self.engine = Engine(self.make_settings(), auth=None, directory=None,
                             history=self.history, totals=self.store)
        app = web.Application(middlewares=[bad_request])
        app["engine"] = self.engine
        app.router.add_get("/api/totals", totals_api)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.history.close()
        self.store.close()
        self.tmp.cleanup()

    async def get(self, query="", status=200):
        response = await self.client.get(f"/api/totals{query}")
        body = await response.json()
        self.assertEqual(response.status, status, body)
        return body

    async def test_week_month_and_year_sums(self):
        for day in ("2026-11-30", "2026-12-06", "2026-12-07"):
            self.engine.daily.count([row(RIDGE, "local", at(f"{day}T08:00:00"), 2.0)], [])
        weeks = await self.get("?from=2026-11-30&to=2026-12-13&by=week")
        self.assertEqual(weeks["timezone"], "America/Denver")
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in weeks["periods"]], [2, 1])
        self.assertEqual(weeks["total"][RIDGE]["talk_seconds"], 6.0)
        self.assertEqual(sorted(weeks["total"]), sorted([HUB, RIDGE]))
        months = await self.get(f"?from=2026-11-01&to=2026-12-31&by=month&nodes={RIDGE}")
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in months["periods"]], [1, 2])
        self.assertEqual(list(months["total"]), [RIDGE])
        year = await self.get("?from=2026-01-01&to=2026-12-31&by=year")
        self.assertEqual(year["periods"][0]["nodes"][RIDGE]["keyups"], 3)
        self.assertIn("transmissions", year["total"][HUB])

    async def test_defaults_to_today(self):
        body = await self.get()
        today = self.engine.daily.day(time.time())
        self.assertEqual((body["enabled"], body["from"], body["to"], body["by"], body["today"]),
                         (True, today, today, "day", today))

    async def test_bad_queries_are_refused(self):
        for query in ("?from=yesterday", "?from=2026-12-09&to=2026-12-01", "?by=fortnight", "?nodes=12345"):
            await self.get(query, status=400)


class StockRangeApiTests(RangeApiTests):
    make_settings = staticmethod(stock_settings)

    async def test_week_month_and_year_sums(self):
        self.engine.daily.count([row("1999", "local", at("2026-12-07T08:00:00"), 2.0)], [])
        body = await self.get("?from=2026-12-07&to=2026-12-07")
        self.assertEqual(body["total"]["1999"]["keyups"], 1)
        self.assertNotIn("transmissions", body["total"]["1998"])

    async def test_off_while_last_heard_is_off(self):
        self.engine.settings.history_enabled = False
        self.assertEqual(await self.get(), {"enabled": False})


class SettingsTests(unittest.TestCase):
    def load(self, history):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text(f"[server]\ndemo = yes\n[history]\n{history}\n")
            return load_settings(path)

    def test_last_heard_is_kept_90_days_by_default(self):
        self.assertEqual(self.load("enabled = yes").history_days, 90)
        self.assertEqual(Settings().history_days, 90)

    def test_days_use_the_system_zone_unless_one_is_set(self):
        self.assertEqual(self.load("enabled = yes").timezone, "")
        self.assertEqual(self.load("timezone = America/Denver").timezone, "America/Denver")

    def test_an_unknown_zone_falls_back_to_the_system_zone(self):
        with self.assertLogs("smelite", "WARNING"):
            self.assertEqual(self.load("timezone = Mars/Olympus").timezone, "")


class StockCountTests(TotalsCase):
    """Without roles every node still gets its own counts, and there are no hub totals."""

    watched = ["1998", "1999"]
    hubs = []

    def test_counts_per_node_and_no_hub_metrics(self):
        noon = at("2026-12-09T12:00:00")
        self.totals.count([row("1999", "local", noon, 3.0), row("1998", "1999", noon, 3.0)],
                          [{**row("1999", "local", noon, 3.0), "hubs": []}])
        nodes = self.today(noon + 10, "1999"), self.today(noon + 10, "1998")
        self.assertEqual(nodes[0], {"keyups": 1, "kerchunks": 0, "talk_seconds": 3.0, "tx_seconds": 0})
        self.assertEqual(nodes[1], {"keyups": 0, "kerchunks": 0, "talk_seconds": 0, "tx_seconds": 0})
