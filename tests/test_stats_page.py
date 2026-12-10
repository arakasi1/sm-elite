"""Stats page (fork feature): day, week, month and year totals with the previous period, and busiest talkers."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.auth import AuthStore, User
from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.history import HistoryStore, Keyup
from smelite.monitor import Engine
from smelite.server import bootstrap
from smelite.sessions import SessionStore
from smelite.statspage import stats_on, stats_page
from smelite.totals import TotalsStore

HUB_DEMO = Path(__file__).resolve().parents[1] / "config" / "hub-demo" / "smelite.ini"
DENVER = ZoneInfo("America/Denver")
HUB, RIDGE = "1993", "1990"


def at(text):
    """A Denver wall-clock time as epoch seconds."""
    return datetime.fromisoformat(text).replace(tzinfo=DENVER).timestamp()


# Thursday 10 December 2026, midday.
NOW = at("2026-12-10T12:00:00")


def network_settings(**changes):
    return Settings(demo=True, timezone="America/Denver", nodes=[
        NodeConfig(node=HUB, host="hub", port=0, user="demo", password="", label="Hub", network=NodeInfo(role="hub")),
        NodeConfig(node=RIDGE, host="ridge", port=0, user="demo", password="", label="Ridge Hill",
                   network=NodeInfo(role="repeater")),
    ], **changes)


def keyup(node, day, seconds=10.0, source="local"):
    started = at(f"{day}T08:00:00")
    return Keyup(node=node, source=source, desc="", started=started, ended=started + seconds).as_dict()


class StatsApiCase(AioHTTPTestCase):
    make_settings = staticmethod(network_settings)

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.history = HistoryStore(root / "history.db")
        self.totals = TotalsStore(root / "totals.db")
        self.sessions = SessionStore(root / "sessions.db")
        self.engine = Engine(self.make_settings(), auth=None, directory=None, history=self.history,
                             totals=self.totals, sessions=self.sessions)

        @web.middleware
        async def role_user(request, handler):
            role = request.headers.get("X-Role")
            request["user"] = User(name="someone", role=role, nodes=None) if role else None
            try:
                return await handler(request)
            except ValueError as exc:  # as server.guard does
                return web.json_response({"error": str(exc)}, status=400)

        app = web.Application(middlewares=[role_user])
        app["engine"] = self.engine
        app.router.add_get("/api/stats", stats_page)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        for store in (self.history, self.totals, self.sessions):
            store.close()
        self.tmp.cleanup()

    async def fetch(self, query="", role=None):
        headers = {"X-Role": role} if role else {}
        with mock.patch("time.time", return_value=NOW):
            return await self.client.get(f"/api/stats?{query}", headers=headers)

    async def get(self, query="", status=200, role=None):
        response = await self.fetch(query, role)
        body = await response.json()
        self.assertEqual(response.status, status, body)
        return body

    def keyups(self, *days, node=RIDGE, seconds=10.0):
        self.engine.daily.count([keyup(node, day, seconds) for day in days], [])


class PeriodTests(StatsApiCase):
    """Each period is a calendar day, week (Monday to Sunday), month or year, compared with the one before."""

    async def test_this_week_so_far_against_the_same_days_last_week(self):
        # Last week: Monday, Thursday (in the compared days) and Friday (after them). This week: Monday and Tuesday.
        self.keyups("2026-11-30", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08")
        body = await self.get("period=week")
        self.assertEqual((body["period"], body["by"], body["today"]), ("week", "day", "2026-12-10"))
        self.assertEqual((body["start"], body["end"]), ("2026-12-07", "2026-12-13"))
        current, previous = body["current"], body["previous"]
        self.assertEqual((current["from"], current["to"]), ("2026-12-07", "2026-12-10"))
        self.assertEqual((previous["from"], previous["to"]), ("2026-11-30", "2026-12-03"))
        self.assertEqual(current["total"][RIDGE]["keyups"], 2)
        self.assertEqual(previous["total"][RIDGE]["keyups"], 2)
        self.assertEqual(current["total"][RIDGE]["talk_seconds"], 20.0)
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in current["periods"]], [1, 1, 0, 0])

    async def test_this_month_so_far_by_day(self):
        self.keyups("2026-11-05", "2026-11-10", "2026-11-11", "2026-12-01", "2026-12-02", "2026-12-02")
        body = await self.get("period=month")
        current, previous = body["current"], body["previous"]
        self.assertEqual((body["start"], body["end"], body["by"]), ("2026-12-01", "2026-12-31", "day"))
        self.assertEqual((current["from"], current["to"], len(current["periods"])), ("2026-12-01", "2026-12-10", 10))
        self.assertEqual((previous["from"], previous["to"]), ("2026-11-01", "2026-11-10"))
        self.assertEqual((current["total"][RIDGE]["keyups"], previous["total"][RIDGE]["keyups"]), (3, 2))

    async def test_this_year_so_far_by_month(self):
        self.keyups("2025-03-01", "2025-12-10", "2025-12-11", "2026-01-15", "2026-06-30", "2026-12-09")
        body = await self.get("period=year")
        current, previous = body["current"], body["previous"]
        self.assertEqual((body["start"], body["end"], body["by"]), ("2026-01-01", "2026-12-31", "month"))
        self.assertEqual((current["from"], current["to"]), ("2026-01-01", "2026-12-10"))
        self.assertEqual((previous["from"], previous["to"]), ("2025-01-01", "2025-12-10"))
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in current["periods"]],
                         [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1])
        self.assertEqual((current["total"][RIDGE]["keyups"], previous["total"][RIDGE]["keyups"]), (3, 2))

    async def test_a_past_period_is_compared_whole(self):
        self.keyups("2026-10-31", "2026-11-30", "2026-11-01")
        body = await self.get("period=month&day=2026-11-17")
        self.assertEqual((body["current"]["from"], body["current"]["to"]), ("2026-11-01", "2026-11-30"))
        self.assertEqual((body["previous"]["from"], body["previous"]["to"]), ("2026-10-01", "2026-10-31"))
        self.assertEqual((body["current"]["total"][RIDGE]["keyups"], body["previous"]["total"][RIDGE]["keyups"]), (2, 1))

    async def test_a_month_longer_than_the_one_before_compares_with_all_of_it(self):
        body = await self.get("period=month&day=2026-03-31")
        self.assertEqual((body["previous"]["from"], body["previous"]["to"]), ("2026-02-01", "2026-02-28"))

    async def test_a_day_against_the_day_before(self):
        self.keyups("2026-12-09", "2026-12-10", "2026-12-10")
        body = await self.get("period=day")
        self.assertEqual((body["current"]["from"], body["current"]["to"]), ("2026-12-10", "2026-12-10"))
        self.assertEqual((body["previous"]["from"], body["previous"]["to"]), ("2026-12-09", "2026-12-09"))
        self.assertEqual((body["current"]["total"][RIDGE]["keyups"], body["previous"]["total"][RIDGE]["keyups"]), (2, 1))

    async def test_bad_queries_are_refused(self):
        for query in ("period=fortnight", "day=yesterday", "day=2026-12-11", "day=2026-13-01", "day=0001-01-01"):
            await self.get(query, status=400)

    async def test_qsos_per_hub_by_day_against_last_week(self):
        # Fork feature (QSOs): two overs make a QSO; last Tuesday had one, this Monday and Tuesday one each.
        for day in ("2026-12-01", "2026-12-07", "2026-12-08"):
            first = keyup(RIDGE, day, 5.0)
            answer = {**first, "started": first["started"] + 30, "ended": first["ended"] + 30}
            self.engine.daily.count([], [{**item, "hubs": [HUB], "kerchunk": False} for item in (first, answer)])
        body = await self.get("period=week")
        current, previous = body["current"], body["previous"]
        self.assertEqual([period["nodes"][HUB]["qsos"] for period in current["periods"]], [1, 1, 0, 0])
        self.assertEqual((current["total"][HUB]["qsos"], previous["total"][HUB]["qsos"]), (2, 1))
        self.assertEqual((current["total"][HUB]["qso_seconds"], current["total"][HUB]["qso_longest_seconds"]), (70.0, 35.0))
        self.assertEqual(current["total"][RIDGE]["qsos"], 2)
        self.assertEqual(body["qso_quiet_seconds"], 300)


class SessionStatsTests(StatsApiCase):
    """Sessions by class from the daily totals, and the busiest outside talkers from connection history."""

    make_settings = staticmethod(lambda: network_settings(sessions_enabled=True))

    def session(self, remote, cls, day, talks=(), node=HUB, ip="198.51.100.40", desc="", isp=""):
        connected = at(f"{day}T09:00:00")
        found = self.sessions.insert(node, remote, desc or f"Station {remote}", ip, cls, "IN", connected, connected, isp=isp)
        for seconds in talks:
            self.sessions.add_keyup(found, seconds)
        self.sessions.close_session(found, connected + 3600)
        self.totals.add({(day, node, f"sessions_{cls}"): 1})

    async def test_sessions_by_class_are_summed_over_the_period(self):
        self.session("1981", "visitor", "2026-12-07")
        self.session("1981", "visitor", "2026-12-08")
        self.session("1982", "member", "2026-12-09")
        self.session("1981", "visitor", "2026-12-01")
        body = await self.get("period=week")
        self.assertEqual((body["current"]["total"][HUB]["sessions_visitor"], body["current"]["total"][HUB]["sessions_member"]),
                         (2, 1))
        self.assertEqual(body["previous"]["total"][HUB]["sessions_visitor"], 1)

    async def test_busiest_outside_talkers_on_each_hub_in_the_period(self):
        self.session("1981", "visitor", "2026-12-07", talks=(20.0, 30.0))
        self.session("1981", "visitor", "2026-12-09", talks=(15.0,))
        self.session("N0APP", "member", "2026-12-08", talks=(90.0,), desc="Direct client")
        self.session("1983", "visitor", "2026-12-08")  # linked, never talked
        self.session("1991", "club", "2026-12-08", talks=(300.0,))  # our own node, not an outsider
        self.session("1996", "partner", "2026-12-08", talks=(300.0,))
        self.session("60000", "visitor", "2026-12-04", talks=(500.0,))  # last week
        self.session("61000", "visitor", "2026-12-08", talks=(500.0,), node=RIDGE)  # not on a hub
        talkers = (await self.get("period=week"))["talkers"]
        self.assertEqual((talkers["enabled"], talkers["keep_days"]), (True, 90))
        self.assertEqual(list(talkers["nodes"]), [HUB])
        self.assertEqual(talkers["nodes"][HUB], [
            {"remote": "N0APP", "desc": "Direct client", "class": "member", "sessions": 1, "keyups": 1, "talk_seconds": 90.0},
            {"remote": "1981", "desc": "Station 1981", "class": "visitor", "sessions": 2, "keyups": 3, "talk_seconds": 65.0},
        ])

    async def test_a_talker_counts_every_session_and_shows_its_latest_name(self):
        self.session("1981", "visitor", "2026-12-07", talks=(20.0,), desc="Old name")
        self.session("1981", "member", "2026-12-09", desc="New name")  # linked again, never talked
        self.assertEqual((await self.get("period=week"))["talkers"]["nodes"][HUB], [
            {"remote": "1981", "desc": "New name", "class": "member", "sessions": 2, "keyups": 1, "talk_seconds": 20.0},
        ])

    async def test_nobody_sees_an_address_on_the_stats_page(self):
        self.session("1981", "visitor", "2026-12-07", talks=(20.0,), ip="198.51.100.77", isp="Example Telecom")
        for role in (None, "viewer", "operator", "admin"):
            response = await self.fetch("period=week", role)
            text = await response.text()
            self.assertEqual(response.status, 200)
            self.assertIn("1981", text)
            self.assertNotIn("198.51.100", text)
            self.assertNotIn('"ip"', text)
            self.assertNotIn("Example Telecom", text)
            self.assertNotIn('"isp"', text)

    async def test_talkers_say_when_connection_history_is_off(self):
        self.engine.sessions = None
        self.session("1981", "visitor", "2026-12-07", talks=(20.0,))
        self.assertEqual((await self.get("period=week"))["talkers"], {"enabled": False})


def stock_settings(**changes):
    return Settings(demo=True, nodes=[
        NodeConfig(node=node, host="demo", port=0, user="demo", password="") for node in ("1998", "1999")
    ], **changes)


class SwitchTests(unittest.TestCase):
    """The page is on for sites with roles; a site without them turns it on with ``[history] stats_page = yes``."""

    def load(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text(f"[server]\ndemo = yes\n{text}\n")
            return load_settings(path)

    def test_the_setting_defaults_to_auto_and_reads_yes_and_no(self):
        self.assertEqual(self.load("").stats_page, "auto")
        self.assertEqual(self.load("[history]\nstats_page = yes").stats_page, "yes")
        self.assertEqual(self.load("[history]\nstats_page = no").stats_page, "no")
        with self.assertLogs("smelite", "WARNING"):
            self.assertEqual(self.load("[history]\nstats_page = maybe").stats_page, "auto")

    def test_on_with_roles_off_without_unless_asked(self):
        cases = [
            (network_settings(), True),
            (network_settings(stats_page="no"), False),
            (network_settings(history_enabled=False), False),
            (stock_settings(), False),
            (stock_settings(stats_page="yes"), True),
            (stock_settings(stats_page="yes", history_enabled=False), False),
        ]
        for settings, expected in cases:
            self.assertEqual(stats_on(settings), expected, settings)


class StockStatsTests(StatsApiCase):
    """A site without roles: off unless asked for; then every node is a node, and has its talkers."""

    make_settings = staticmethod(stock_settings)

    async def test_off_by_default(self):
        self.assertEqual(await self.get("period=week"), {"enabled": False})

    async def test_asked_for_it_counts_every_node_without_hub_figures(self):
        self.engine.settings.stats_page = "yes"
        self.engine.sessions = object()  # connection history on
        self.engine.daily.count([keyup("1999", "2026-12-08")], [])
        connected = at("2026-12-08T09:00:00")
        found = self.sessions.insert("1998", "27339", "Station", "192.0.2.9", "visitor", "IN", connected, connected)
        self.sessions.add_keyup(found, 12.0)
        body = await self.get("period=week")
        self.assertEqual(body["current"]["total"]["1999"]["keyups"], 1)
        self.assertNotIn("transmissions", body["current"]["total"]["1998"])
        # Fork feature (QSOs): they need hubs, so a site without roles gets none.
        self.assertNotIn("qso_quiet_seconds", body)
        self.assertNotIn("qsos", body["current"]["total"]["1999"])
        self.assertEqual(list(body["talkers"]["nodes"]), ["1998", "1999"])
        self.assertEqual([item["remote"] for item in body["talkers"]["nodes"]["1998"]], ["27339"])


class BootstrapTests(AioHTTPTestCase):
    """The page tells the browser whether to offer the Stats button."""

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = AuthStore(Path(self.tmp.name) / "smelite.db")
        self.totals = TotalsStore(Path(self.tmp.name) / "totals.db")
        self.engine = Engine(stock_settings(), auth=self.auth, directory=None, totals=self.totals)

        @web.middleware
        async def no_user(request, handler):
            request["user"] = None
            return await handler(request)

        app = web.Application(middlewares=[no_user])
        app["engine"] = self.engine
        app.router.add_get("/api/bootstrap", bootstrap)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.auth.close()
        self.totals.close()
        self.tmp.cleanup()

    async def flag(self):
        response = await self.client.get("/api/bootstrap")
        return (await response.json())["stats_page"]

    async def test_stock_sites_get_no_stats_button_unless_they_ask(self):
        self.assertFalse(await self.flag())
        self.engine.settings.stats_page = "yes"
        self.assertTrue(await self.flag())

    async def test_the_hub_demo_offers_it(self):
        self.engine.settings = load_settings(HUB_DEMO)
        self.assertTrue(await self.flag())


if __name__ == "__main__":
    unittest.main()
