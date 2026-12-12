"""Connection history (fork feature): one session per link, with its IP, class, key-ups and talk time."""

import csv
import io
import json
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite import demo
from smelite.auth import User

from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.history import HistoryStore
from smelite.monitor import Engine
from smelite.server import sessions_csv, sessions_list
from smelite.link_class import ClassRule
from smelite.sessions import CLUB, VISITOR, MEMBER, PARTNER, SessionStore, SessionTracker, classify, parse_allowlist
from smelite.totals import KEPT_ON_REBUILD, DailyTotals, TotalsStore

REPO = Path(__file__).resolve().parents[1]
HUB_DEMO = REPO / "config" / "hub-demo" / "smelite.ini"

HUB, EVENT, RIDGE, VALLEY = "1993", "1994", "1990", "1996"
OUTSIDE, APP = "1981", "N0APP"
NOW = 1_800_000_000.0


def conn(node, elapsed, ip="192.0.2.7", ptt=False, since_key=-1, since_unkey=-1, desc="", direction="IN",
         state="ESTABLISHED"):
    return {
        "node": node,
        "desc": desc or f"Station {node}",
        "ip": ip,
        "reconnects": 0,
        "direction": direction,
        "elapsed": elapsed,
        "state": state,
        "mode": "Transceive",
        "ptt": ptt,
        "since_key": since_key,
        "since_unkey": since_unkey,
    }


def snap(node, *conns, online=True):
    return {"node": node, "rx_keyed": False, "tx_keyed": False, "conns": list(conns), "online": online}


def rule(watched, hubs, partners=(), members=()):
    """The class rule for these nodes, with the hubs dialing out."""
    return ClassRule(frozenset(watched), frozenset(partners), frozenset(hubs), {entry.upper() for entry in members})


class TrackerCase(unittest.TestCase):
    watched = [HUB, EVENT, RIDGE, VALLEY]
    hubs = [HUB, EVENT]
    partners = {VALLEY}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "sessions.db"
        self.store = SessionStore(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def tracker(self, store=None, isp=None):
        return SessionTracker(store or self.store, self.watched, self.hubs, rule(self.watched, self.hubs, self.partners), isp=isp)

    def rows(self):
        return self.store.find(limit=100)


class SessionTrackerTests(TrackerCase):
    def test_a_link_that_appears_then_drops_makes_one_session(self):
        tracker = self.tracker()
        opened = tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:05")), 1000.0)
        self.assertEqual([(item["node"], item["remote"], item["class"]) for item in opened], [(HUB, OUTSIDE, VISITOR)])
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:15", ptt=True, since_key=2)), 1010.0)
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:20", since_key=7, since_unkey=1)), 1015.0)
        self.assertEqual(tracker.observe(snap(HUB), 1016.0), [])
        [row] = self.rows()
        self.assertEqual(row["node"], HUB)
        self.assertEqual(row["remote"], OUTSIDE)
        self.assertEqual(row["desc"], f"Station {OUTSIDE}")
        self.assertEqual(row["ip"], "192.0.2.7")
        self.assertEqual(row["class"], VISITOR)
        self.assertEqual(row["connected"], 995.0)
        # The drop happened after the last poll that still listed it.
        self.assertEqual(row["disconnected"], 1015.0)
        self.assertFalse(row["active"])
        self.assertEqual(row["keyups"], 1)
        self.assertEqual(row["talk_seconds"], 6.0)

    def test_an_open_session_is_active_until_it_drops(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "01:00:00")), 5000.0)
        [row] = self.rows()
        self.assertTrue(row["active"])
        self.assertIsNone(row["disconnected"])
        self.assertEqual(row["connected"], 1400.0)

    def test_a_restart_with_the_link_still_up_keeps_one_session(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00")), 1000.0)
        tracker.flush()
        self.store.close()
        self.store = SessionStore(self.path)
        again = self.tracker()
        self.assertEqual(again.observe(snap(HUB, conn(OUTSIDE, "00:11:41")), 1101.0), [])
        tracker_rows = self.rows()
        self.assertEqual(len(tracker_rows), 1)
        self.assertTrue(tracker_rows[0]["active"])
        self.assertEqual(tracker_rows[0]["connected"], 400.0)

    def test_a_restart_after_the_link_dropped_closes_it_at_the_last_poll_seen(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00")), 1000.0)
        tracker.flush()
        again = self.tracker()
        again.observe(snap(HUB), 2000.0)
        [row] = self.rows()
        self.assertFalse(row["active"])
        self.assertEqual(row["disconnected"], 1000.0)

    def test_a_link_that_came_back_while_we_were_away_is_a_new_session(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00")), 1000.0)
        tracker.flush()
        again = self.tracker()
        opened = again.observe(snap(HUB, conn(OUTSIDE, "00:00:30")), 2000.0)
        self.assertEqual(len(opened), 1)
        old, new = sorted(self.rows(), key=lambda row: row["connected"])
        self.assertEqual((old["connected"], old["disconnected"]), (400.0, 1000.0))
        self.assertEqual((new["connected"], new["disconnected"]), (1970.0, None))

    def test_a_quick_reconnect_between_polls_is_a_new_session(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00")), 1000.0)
        opened = tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:01")), 1001.0)
        self.assertEqual(len(opened), 1)
        self.assertEqual(sorted((row["connected"], row["disconnected"]) for row in self.rows()), [(400.0, 1000.0), (1000.0, None)])

    def test_a_link_that_never_establishes_is_no_session(self):
        tracker = self.tracker()
        for second in range(5):
            self.assertEqual(tracker.observe(snap(HUB, conn(OUTSIDE, f"00:00:0{second}", state="CONNECTING")), 1000.0 + second), [])
        self.assertEqual(self.rows(), [])
        opened = tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:06")), 1006.0)
        self.assertEqual(len(opened), 1)

    def test_a_long_link_stays_one_session_when_its_timer_lags_our_clock(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00")), 1000.0)
        # Ten hours on, the link's timer is 20 s behind our clock.
        for hour in range(1, 11):
            lag = 2 * hour
            up = 600 + hour * 3600 - lag
            elapsed = f"{up // 3600:02d}:{up % 3600 // 60:02d}:{up % 60:02d}"
            self.assertEqual(tracker.observe(snap(HUB, conn(OUTSIDE, elapsed)), 1000.0 + hour * 3600), [])
        [row] = self.rows()
        self.assertTrue(row["active"])

    def test_our_clock_jumping_ahead_does_not_split_a_session(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "02:00:00")), 10000.0)
        tracker.observe(snap(HUB, conn(OUTSIDE, "02:00:01")), 10001.0)
        # The host's clock is set an hour ahead between two polls.
        self.assertEqual(tracker.observe(snap(HUB, conn(OUTSIDE, "02:00:02")), 13602.0), [])
        self.assertEqual(len(self.rows()), 1)

    def test_a_failed_poll_ends_nothing(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00")), 1000.0)
        tracker.observe(snap(HUB, online=False), 1001.0)
        self.assertEqual(tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:05")), 1005.0), [])
        [row] = self.rows()
        self.assertTrue(row["active"])

    def test_a_node_unreadable_for_long_closes_its_sessions_and_resumes_them_if_still_up(self):
        tracker = self.tracker()
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00")), 1000.0)
        tracker.observe(snap(HUB, online=False), 1001.0)
        tracker.observe(snap(HUB, online=False), 1400.0)
        [row] = self.rows()
        self.assertEqual(row["disconnected"], 1000.0)
        # Back with the same link: the same session, not a second one, and not counted again.
        self.assertEqual(tracker.observe(snap(HUB, conn(OUTSIDE, "00:26:40")), 2000.0), [])
        [row] = self.rows()
        self.assertTrue(row["active"])

    def test_a_link_between_two_watched_nodes_is_one_session_on_the_hub(self):
        tracker = self.tracker()
        tracker.observe(snap(RIDGE, conn(HUB, "00:05:00", direction="OUT")), 1000.0)
        tracker.observe(snap(HUB, conn(RIDGE, "00:05:00")), 1000.5)
        [row] = self.rows()
        self.assertEqual((row["node"], row["remote"], row["class"]), (HUB, RIDGE, CLUB))

    def test_without_roles_a_watched_link_goes_on_the_first_node_in_order(self):
        tracker = SessionTracker(self.store, ["1999", "1998"], [], rule(["1999", "1998"], []))
        tracker.observe(snap("1998", conn("1999", "00:05:00")), 1000.0)
        tracker.observe(snap("1999", conn("1998", "00:05:00")), 1000.0)
        [row] = self.rows()
        self.assertEqual((row["node"], row["remote"]), ("1999", "1998"))

    def test_classes(self):
        tracker = self.tracker()
        tracker.rule.set_members({"1982", "W7ABC"})
        tracker.observe(
            snap(HUB, conn(VALLEY, "00:01:00"), conn("1982", "00:01:00"), conn("w7abc", "00:01:00"), conn(APP, "00:01:00")),
            1000.0,
        )
        tracker.observe(snap(VALLEY, conn("1985", "00:01:00"), conn("1982", "00:01:00")), 1000.0)
        found = {(row["node"], row["remote"]): row["class"] for row in self.rows()}
        self.assertEqual(found, {
            (HUB, VALLEY): PARTNER,
            (HUB, "1982"): MEMBER,
            (HUB, "w7abc"): MEMBER,
            (HUB, APP): VISITOR,
            # Partner is the far end only: whoever links into a partner repeater is classed as anywhere else.
            (VALLEY, "1985"): VISITOR,
            (VALLEY, "1982"): MEMBER,
        })


class FakeIsp:
    """An ISP database (smelite.isp.IspLookup) with fixed answers, counting lookups."""

    def __init__(self, names=None, present=True):
        self.names = names or {}
        self.present = present
        self.asked = []

    def available(self):
        return self.present

    def lookup(self, ip):
        self.asked.append(ip)
        return self.names.get(ip, "") if self.present else ""


class IspTests(TrackerCase):
    """Fork feature (ISP lookup): looked up once when a session starts, and kept with it."""

    def test_the_isp_is_looked_up_once_when_a_session_starts(self):
        isp = FakeIsp({"203.0.113.9": "Example Telecom"})
        tracker = self.tracker(isp=isp)
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:05", ip="203.0.113.9")), 1000.0)
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:15", ip="203.0.113.9")), 1010.0)
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:25", ip="203.0.113.9")), 1020.0)
        [row] = self.rows()
        self.assertEqual(row["isp"], "Example Telecom")
        self.assertEqual(isp.asked, ["203.0.113.9"])

    def test_no_database_leaves_the_isp_blank(self):
        tracker = self.tracker(isp=FakeIsp(present=False))
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:05", ip="203.0.113.9"), conn(APP, "00:00:05", ip=None)), 1000.0)
        self.assertEqual([row["isp"] for row in self.rows()], ["", ""])
        self.tracker().observe(snap(EVENT, conn("1983", "00:00:05")), 1000.0)
        self.assertEqual({row["isp"] for row in self.rows()}, {""})

    def test_a_lookup_that_fails_still_records_the_session(self):
        class Broken(FakeIsp):
            def lookup(self, ip):
                raise RuntimeError("damaged")

        tracker = self.tracker(isp=Broken())
        with self.assertLogs("smelite.sessions", "WARNING"):
            tracker.observe(snap(HUB, conn(OUTSIDE, "00:00:05")), 1000.0)
        [row] = self.rows()
        self.assertEqual((row["remote"], row["isp"]), (OUTSIDE, ""))

    def test_sessions_saved_before_the_isp_column_existed_read_blank(self):
        self.store.close()
        self.path.unlink()
        db = sqlite3.connect(self.path)
        db.execute(
            "CREATE TABLE sessions (id INTEGER PRIMARY KEY, node TEXT NOT NULL, remote TEXT NOT NULL,"
            " desc TEXT NOT NULL DEFAULT '', ip TEXT, class TEXT NOT NULL DEFAULT 'visitor',"
            " direction TEXT NOT NULL DEFAULT '', connected REAL NOT NULL, disconnected REAL,"
            " last_seen REAL NOT NULL, keyups INTEGER NOT NULL DEFAULT 0, talk_seconds REAL NOT NULL DEFAULT 0)"
        )
        db.execute("INSERT INTO sessions (node, remote, ip, connected, last_seen) VALUES ('1993', '1981', '192.0.2.7', 1, 2)")
        db.commit()
        db.close()
        self.store = SessionStore(self.path)
        [row] = self.rows()
        self.assertEqual((row["remote"], row["ip"], row["isp"]), (OUTSIDE, "192.0.2.7", ""))
        # Running the schema step again (as a settings restore does) is harmless.
        self.store._init()
        isp = FakeIsp({"203.0.113.9": "Example Telecom"})
        self.tracker(isp=isp).observe(
            snap(EVENT, conn("1983", "00:00:05", ip="203.0.113.9")), 1000.0
        )
        self.assertEqual({row["remote"]: row["isp"] for row in self.rows()}, {OUTSIDE: "", "1983": "Example Telecom"})


class ClassTests(unittest.TestCase):
    def test_class_from_an_allowlist_listing(self):
        raw = "\n".join([
            "Response: Success",
            "Output: /allowlist/1993/1981                             : Ann",
            "Output: /allowlist/1993/W7ABC                             : app user",
            "Output: /allowlist/1994/1982                             : another node's list",
            "Output: 2 results found.",
        ])
        members = parse_allowlist(raw, "1993")
        self.assertEqual(members, {"1981", "W7ABC"})
        watched, partners = ["1993"], set()
        self.assertEqual(classify("1993", "1981", "IN", ours=watched, partners=partners, members=members), MEMBER)
        self.assertEqual(classify("1993", "w7abc", "IN", ours=watched, partners=partners, members=members), MEMBER)
        # Exact matches only.
        self.assertEqual(classify("1993", "19811", "IN", ours=watched, partners=partners, members=members), VISITOR)
        self.assertEqual(classify("1993", "W7ABC-P", "IN", ours=watched, partners=partners, members=members), VISITOR)
        self.assertEqual(classify("1993", "1982", "IN", ours=watched, partners=partners, members=members), VISITOR)

    def test_no_allowlist_means_no_members(self):
        self.assertEqual(parse_allowlist("Response: Success\nOutput: 0 results found.", "1993"), set())


class SettingsTests(unittest.TestCase):
    def test_off_by_default(self):
        self.assertFalse(Settings().sessions_enabled)
        self.assertFalse(load_settings(REPO / "config" / "smelite.ini").sessions_enabled)

    def test_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text("[sessions]\nenabled = yes\nkeep_days = 30\n", encoding="utf-8")
            settings = load_settings(path)
        self.assertTrue(settings.sessions_enabled)
        self.assertEqual(settings.sessions_days, 30)
        self.assertEqual(Settings().sessions_days, 90)

    def test_the_isp_database_is_in_the_data_folder_unless_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text("[server]\ndata_dir = state\n", encoding="utf-8")
            self.assertEqual(load_settings(path).isp_database, (Path(tmp) / "state" / "dbip-asn-lite.mmdb").resolve())
            path.write_text("[sessions]\nisp_database = /srv/geo/asn.mmdb\n", encoding="utf-8")
            self.assertEqual(load_settings(path).isp_database, Path("/srv/geo/asn.mmdb"))


class TotalsTests(unittest.TestCase):
    def test_sessions_by_class_are_counts_that_survive_a_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TotalsStore(Path(tmp) / "totals.db")
            history = HistoryStore(Path(tmp) / "history.db")
            daily = DailyTotals(store, [HUB], [HUB], None, 1.5)
            now = 1_800_000_000.0
            day = daily.day(now)
            store.add({(day, HUB, "sessions_visitor"): 2, (day, HUB, "sessions_member"): 1})
            daily.rebuild(history, now)
            found = daily.range(day, day)["total"][HUB]
            self.assertEqual((found["sessions_visitor"], found["sessions_member"]), (2, 1))
            self.assertIsInstance(found["sessions_visitor"], int)
            self.assertIn("sessions_club", KEPT_ON_REBUILD)
            store.close()
            history.close()


def demo_settings(**changes):
    nodes = [
        NodeConfig(node="1998", host="demo", port=0, user="demo", password=""),
        NodeConfig(node="1999", host="demo", port=0, user="demo", password=""),
    ]
    return Settings(demo=True, nodes=nodes, **changes)


class EngineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.sessions = SessionStore(self.data / "sessions.db")
        self.totals = TotalsStore(self.data / "totals.db")

    def tearDown(self):
        self.sessions.close()
        self.totals.close()
        self.tmp.cleanup()

    def engine(self, **changes):
        return Engine(demo_settings(**changes), auth=None, directory=None, totals=self.totals, sessions=self.sessions)

    async def test_polls_record_sessions_and_count_them_by_class_even_with_last_heard_off(self):
        engine = self.engine(sessions_enabled=True, history_enabled=False)
        await engine._poll_group(["1998"], set())
        rows = self.sessions.find()
        self.assertEqual(sorted(row["remote"] for row in rows), ["27339", "28404", "3000001"])
        self.assertEqual({row["class"] for row in rows}, {VISITOR})
        # Each on the day it connected, which for a link up over an hour may be yesterday.
        first, last = (engine.daily.day(when) for when in (min(row["connected"] for row in rows), time.time()))
        totals = engine.daily.range(first, last)["total"]["1998"]
        self.assertEqual(totals["sessions_visitor"], 3)
        # The next poll sees the same links: nothing new.
        await engine._poll_group(["1998"], set())
        self.assertEqual(len(self.sessions.find()), 3)

    async def test_sessions_get_their_isp_from_the_database_file(self):
        path = self.data / "dbip-asn-lite.mmdb"
        path.write_bytes(b"fixture")
        module = types.ModuleType("maxminddb")
        names = {"192.0.2.10": {"autonomous_system_organization": "Example Telecom"}}
        module.open_database = lambda name: SimpleNamespace(get=names.get, close=lambda: None)
        with mock.patch.dict(sys.modules, {"maxminddb": module}):
            engine = self.engine(sessions_enabled=True, isp_database=path)
            await engine._poll_group(["1998"], set())
        found = {row["remote"]: row["isp"] for row in self.sessions.find()}
        self.assertEqual(found, {"27339": "Example Telecom", "28404": "", "3000001": ""})

    async def test_without_the_database_file_isps_are_blank(self):
        engine = self.engine(sessions_enabled=True, isp_database=self.data / "missing.mmdb")
        await engine._poll_group(["1998"], set())
        self.assertEqual({row["isp"] for row in self.sessions.find()}, {""})
        self.assertFalse(engine.sessions.isp.available())

    async def test_nothing_is_recorded_when_off(self):
        engine = self.engine()
        self.assertIsNone(engine.sessions)
        await engine._poll_group(["1998"], set())
        self.assertEqual(self.sessions.find(), [])

    async def test_every_node_is_polled_while_sessions_are_on(self):
        engine = self.engine(sessions_enabled=True, history_enabled=False)
        self.assertEqual(engine._polled(set()), {"1998", "1999"})
        self.assertEqual(self.engine(history_enabled=False)._polled(set()), set())

    async def test_members_come_from_the_hub_allowlists(self):
        engine = Engine(load_settings(HUB_DEMO), auth=None, directory=None, sessions=self.sessions)
        engine.settings.sessions_enabled = True
        engine.sessions = engine._session_tracker(self.sessions)
        await engine.refresh_members()
        self.assertTrue(engine.class_rule.members)
        for member in engine.class_rule.members:
            self.assertEqual(member, member.upper())


# The partner hub model (#45): a club hub, a partner's hub and repeater (operator-tagged), and a club repeater.
CLUB_HUB, PARTNER_HUB, CLUB_RPT, PARTNER_RPT = "1993", "1997", "1990", "1996"
ON_CLUB_LIST, ON_PARTNER_LIST = "1982", "W7PTR"


class PartnerHubTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sessions = SessionStore(Path(self.tmp.name) / "sessions.db")

    def tearDown(self):
        self.sessions.close()
        self.tmp.cleanup()

    async def engine(self, roles, lists):
        nodes = [
            NodeConfig(node=node, host="demo", port=0, user="demo", password="", network=NodeInfo(**info))
            for node, info in roles.items()
        ]
        engine = Engine(Settings(demo=True, nodes=nodes, sessions_enabled=True), auth=None, directory=None,
                        sessions=self.sessions)
        for node, entries in lists.items():
            engine._demo_access[("allowlist", node)] = {entry: "" for entry in entries}
        await engine.refresh_members()
        return engine

    def classes(self, engine, *snapshots):
        for snapshot in snapshots:
            engine.sessions.observe(snapshot, 1000.0)
        return {(row["node"], row["remote"]): row["class"] for row in self.sessions.find()}

    async def test_any_operator_tagged_node_is_a_partner_and_only_club_hubs_make_members(self):
        engine = await self.engine(
            {
                CLUB_HUB: {"role": "hub"},
                PARTNER_HUB: {"role": "hub", "operator": "PTR"},
                CLUB_RPT: {"role": "repeater"},
                PARTNER_RPT: {"role": "repeater", "operator": "PTR"},
            },
            {CLUB_HUB: [ON_CLUB_LIST], PARTNER_HUB: [ON_PARTNER_LIST], PARTNER_RPT: [ON_PARTNER_LIST]},
        )
        found = self.classes(
            engine,
            snap(CLUB_HUB, conn(PARTNER_HUB, "00:01:00"), conn(PARTNER_RPT, "00:01:00"), conn(CLUB_RPT, "00:01:00"),
                 conn(ON_PARTNER_LIST, "00:01:00")),
            snap(PARTNER_HUB, conn(ON_CLUB_LIST, "00:01:00"), conn(ON_PARTNER_LIST, "00:01:00")),
        )
        self.assertEqual(found, {
            # The far end is tagged, hub or repeater: Partner.
            (CLUB_HUB, PARTNER_HUB): PARTNER,
            (CLUB_HUB, PARTNER_RPT): PARTNER,
            (CLUB_HUB, CLUB_RPT): CLUB,
            # A partner's allowlist makes no Members, on its own hub or anywhere else.
            (CLUB_HUB, ON_PARTNER_LIST): VISITOR,
            (PARTNER_HUB, ON_PARTNER_LIST): VISITOR,
            # A club member is a Member anywhere, the partner's hub included.
            (PARTNER_HUB, ON_CLUB_LIST): MEMBER,
        })

    async def test_the_hub_demo_reads_its_partner_hub_and_repeater_as_partners(self):
        engine = Engine(load_settings(HUB_DEMO), auth=None, directory=None, sessions=self.sessions)
        engine.settings.sessions_enabled = True
        engine.sessions = engine._session_tracker(self.sessions)
        await engine.refresh_members()
        now = 1_800_000_000.0 - 1_800_000_000.0 % 180 + 30  # the partner hub is joined
        for node in engine.settings.monitored_ids():
            engine.sessions.observe(demo.snapshot(node, now), now)
        found = {(row["node"], row["remote"]): row["class"] for row in self.sessions.find()}
        # The club hub comes first in nodes.ini, so it keeps the hubs' link, and reads Partner.
        self.assertEqual(found[(CLUB_HUB, PARTNER_HUB)], PARTNER)
        self.assertNotIn((PARTNER_HUB, CLUB_HUB), found)
        self.assertEqual(found[(PARTNER_HUB, PARTNER_RPT)], PARTNER)
        self.assertEqual(found[(PARTNER_HUB, "1985")], VISITOR)

    async def test_a_site_whose_only_hub_is_a_partners_has_no_members(self):
        engine = await self.engine(
            {PARTNER_HUB: {"role": "hub", "operator": "PTR"}, CLUB_RPT: {"role": "repeater"}},
            {PARTNER_HUB: [ON_PARTNER_LIST], CLUB_RPT: [ON_CLUB_LIST]},
        )
        self.assertEqual(engine.class_rule.members, set())
        found = self.classes(engine, snap(PARTNER_HUB, conn(CLUB_RPT, "00:01:00"), conn(ON_PARTNER_LIST, "00:01:00")))
        self.assertEqual(found, {(PARTNER_HUB, CLUB_RPT): CLUB, (PARTNER_HUB, ON_PARTNER_LIST): VISITOR})

    async def test_with_no_hubs_every_allowlist_but_a_partners_counts(self):
        engine = await self.engine(
            {CLUB_RPT: {"role": "repeater"}, PARTNER_RPT: {"role": "repeater", "operator": "PTR"}},
            {CLUB_RPT: [ON_CLUB_LIST], PARTNER_RPT: [ON_PARTNER_LIST]},
        )
        self.assertEqual(engine.class_rule.members, {ON_CLUB_LIST})

    async def test_without_roles_every_nodes_allowlist_counts_and_an_operator_tag_does_nothing(self):
        engine = await self.engine(
            {"1998": {}, "1999": {"operator": "PTR"}},
            {"1998": [ON_CLUB_LIST], "1999": [ON_PARTNER_LIST]},
        )
        found = self.classes(
            engine,
            snap("1998", conn("1999", "00:01:00"), conn(ON_PARTNER_LIST, "00:01:00"), conn(APP, "00:01:00")),
            snap("1999", conn(ON_CLUB_LIST, "00:01:00")),
        )
        self.assertEqual(found, {
            ("1998", "1999"): CLUB,
            ("1998", ON_PARTNER_LIST): MEMBER,
            ("1998", APP): VISITOR,
            ("1999", ON_CLUB_LIST): MEMBER,
        })


class Socket:
    """A websocket stand-in that keeps what it was sent."""

    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class SnapshotPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_websocket_snapshots_carry_no_link_addresses(self):
        engine = Engine(demo_settings(), auth=None, directory=None)
        socket = Socket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, {"1998"})
        await engine._poll_group(["1998"], {"1998"})
        await engine.hub.replay(socket)
        snapshots = [item["data"] for item in socket.sent if item["type"] == "snapshot"]
        self.assertEqual(len(snapshots), 2)
        for data in snapshots:
            self.assertTrue(data["conns"])
            for row in data["conns"]:
                self.assertNotIn("ip", row)

    async def test_no_websocket_message_on_the_hub_demo_carries_an_address(self):
        engine = Engine(load_settings(HUB_DEMO), auth=None, directory=None)
        nodes = set(engine.settings.monitored_ids())
        socket = Socket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, nodes)
        for group in engine._host_groups(nodes):
            await engine._poll_group(group, nodes)
        await engine.hub.replay(socket)
        self.assertIn("network_view", {item["type"] for item in socket.sent})

        def keys(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield key
                    yield from keys(item)
            elif isinstance(value, list):
                for item in value:
                    yield from keys(item)

        self.assertNotIn("ip", set(keys(socket.sent)))
        self.assertNotIn("198.51.100.30", str(socket.sent))


class SessionsApiTests(AioHTTPTestCase):
    """GET /api/sessions and /api/sessions.csv: filters, CSV, and no IP or ISP below operator."""

    ISPS = {"198.51.100.30": "Example Telecom", "198.51.100.31": "Sample Cable", "198.51.100.32": "Demo Wireless"}

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.tmp.name) / "sessions.db")
        self.isp = FakeIsp(self.ISPS)
        tracker = SessionTracker(self.store, [HUB, EVENT, RIDGE], [HUB, EVENT], rule([HUB, EVENT, RIDGE], [HUB, EVENT], members={"1982"}),
                                 isp=self.isp)
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:10:00", ip="198.51.100.30"), conn("1982", "00:05:00", ip="198.51.100.31")), NOW - 7200)
        tracker.observe(snap(HUB, conn(OUTSIDE, "00:11:40", ip="198.51.100.30")), NOW - 7100)
        tracker.observe(snap(EVENT, conn("1983", "00:00:30", ip="198.51.100.32")), NOW - 60)
        self.engine = SimpleNamespace(
            settings=Settings(sessions_enabled=True, nodes=[NodeConfig(node=HUB, host="x", port=0, user="u", password="p", extras=[EVENT]), NodeConfig(node=RIDGE, host="y", port=0, user="u", password="p")]),
            sessions=tracker,
            session_store=self.store,
        )

        @web.middleware
        async def role_user(request, handler):
            role = request.headers.get("X-Role")
            nodes = tuple(request.headers["X-Nodes"].split(",")) if request.headers.get("X-Nodes") else None
            request["user"] = User(name="someone", role=role, nodes=nodes) if role else None
            try:
                return await handler(request)
            except ValueError as exc:  # as server.guard does
                return web.json_response({"error": str(exc)}, status=400)

        app = web.Application(middlewares=[role_user])
        app["engine"] = self.engine
        app.router.add_get("/api/sessions", sessions_list)
        app.router.add_get("/api/sessions.csv", sessions_csv)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.store.close()
        self.tmp.cleanup()

    async def get(self, query="", role=None, path="/api/sessions", nodes=None):
        headers = {"X-Role": role} if role else {}
        if nodes:
            headers["X-Nodes"] = ",".join(nodes)
        with mock.patch("time.time", return_value=NOW):
            response = await self.client.get(f"{path}?{query}", headers=headers)
        return response

    async def items(self, query="", role=None, nodes=None):
        response = await self.get(query, role, nodes=nodes)
        self.assertEqual(response.status, 200)
        return (await response.json())["items"]

    async def test_viewers_and_visitors_get_no_ip_field(self):
        for role in (None, "viewer"):
            response = await self.get("", role)
            text = await response.text()
            self.assertNotIn('"ip"', text)
            self.assertNotIn("198.51.100", text)
            self.assertEqual(len((await response.json())["items"]), 3)

    async def test_operators_and_admins_get_the_ip(self):
        for role in ("operator", "admin"):
            found = {item["remote"]: item["ip"] for item in await self.items("", role)}
            self.assertEqual(found, {OUTSIDE: "198.51.100.30", "1982": "198.51.100.31", "1983": "198.51.100.32"})

    async def test_viewers_cannot_search_by_address(self):
        self.assertEqual(await self.items("q=198.51.100.30", "viewer"), [])
        self.assertEqual([item["remote"] for item in await self.items("q=198.51.100.30", "operator")], [OUTSIDE])

    async def test_filters(self):
        self.assertEqual([item["remote"] for item in await self.items(f"node={EVENT}")], ["1983"])
        self.assertEqual([item["remote"] for item in await self.items("class=member")], ["1982"])
        self.assertEqual([item["remote"] for item in await self.items("state=ended")], ["1982"])
        self.assertEqual(sorted(item["remote"] for item in await self.items("state=active")), sorted(["1983", OUTSIDE]))
        # Past hour: the ones up at some point in it.
        self.assertEqual(sorted(item["remote"] for item in await self.items("hours=1")), sorted(["1983", OUTSIDE]))
        self.assertEqual([item["remote"] for item in await self.items("q=station 1983")], ["1983"])
        active = next(item for item in await self.items(f"node={EVENT}"))
        self.assertTrue(active["active"])
        self.assertEqual(active["seconds"], 90.0)

    async def test_bad_filters_are_refused(self):
        for query in ("class=vip", "state=gone", "node=12345", "hours=-1", "hours=x"):
            self.assertEqual((await self.get(query)).status, 400, query)

    async def test_csv_export(self):
        response = await self.get("class=member", "viewer", path="/api/sessions.csv")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "text/csv")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(await response.text())))
        self.assertNotIn("ip", rows[0])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][rows[0].index("node")], "1982")
        self.assertEqual(rows[1][rows[0].index("class")], "member")
        self.assertNotIn("198.51.100", await response.text())
        response = await self.get("", "operator", path="/api/sessions.csv")
        rows = list(csv.reader(io.StringIO(await response.text())))
        self.assertEqual(len(rows), 4)
        self.assertIn("ip", rows[0])
        self.assertIn("198.51.100.30", [row[rows[0].index("ip")] for row in rows[1:]])
        self.assertIn("Active", [row[rows[0].index("disconnected")] for row in rows[1:]])

    # Fork feature (ISP lookup).

    async def test_viewers_and_visitors_get_no_isp_field(self):
        for role in (None, "viewer"):
            for path in ("/api/sessions", "/api/sessions.csv"):
                text = await (await self.get("", role, path=path)).text()
                self.assertNotIn("isp", text.lower(), (role, path))
                for name in self.ISPS.values():
                    self.assertNotIn(name, text)

    async def test_operators_and_admins_get_the_isp(self):
        for role in ("operator", "admin"):
            response = await self.get("", role)
            data = await response.json()
            self.assertTrue(data["isp"])
            found = {item["remote"]: item["isp"] for item in data["items"]}
            self.assertEqual(found, {OUTSIDE: "Example Telecom", "1982": "Sample Cable", "1983": "Demo Wireless"})

    async def test_the_page_is_told_when_there_is_no_isp_database(self):
        self.isp.present = False
        self.assertFalse((await (await self.get("", "operator")).json())["isp"])
        self.engine.sessions.isp = None
        self.assertFalse((await (await self.get("", "operator")).json())["isp"])

    async def test_viewers_cannot_search_by_isp(self):
        self.assertEqual(await self.items("q=telecom", "viewer"), [])
        self.assertEqual(await self.items("q=telecom"), [])
        self.assertEqual([item["remote"] for item in await self.items("q=telecom", "operator")], [OUTSIDE])

    async def test_csv_has_the_isp_for_operators(self):
        rows = list(csv.reader(io.StringIO(await (await self.get("", "operator", path="/api/sessions.csv")).text())))
        self.assertEqual(rows[0][-2:], ["ip", "isp"])
        found = {row[rows[0].index("node")]: row[rows[0].index("isp")] for row in rows[1:]}
        self.assertEqual(found, {OUTSIDE: "Example Telecom", "1982": "Sample Cable", "1983": "Demo Wireless"})

    # An operator limited to some nodes sees addresses and ISPs on those nodes' sessions only.

    async def test_a_node_limited_operator_gets_private_fields_on_their_nodes_only(self):
        data = await (await self.get("", "operator", nodes=[EVENT])).json()
        self.assertTrue(data["private"])
        by_remote = {item["remote"]: item for item in data["items"]}
        self.assertEqual((by_remote["1983"]["ip"], by_remote["1983"]["isp"]), ("198.51.100.32", "Demo Wireless"))
        for remote in (OUTSIDE, "1982"):
            self.assertNotIn("ip", by_remote[remote])
            self.assertNotIn("isp", by_remote[remote])
        text = json.dumps(data)
        for hidden in ("198.51.100.30", "198.51.100.31", "Example Telecom", "Sample Cable"):
            self.assertNotIn(hidden, text)

    async def test_a_node_limited_operator_cannot_search_other_nodes_by_address_or_isp(self):
        for query in ("q=198.51.100.30", "q=telecom", "q=198.51.100"):
            found = [item["remote"] for item in await self.items(query, "operator", nodes=[EVENT])]
            self.assertEqual(found, ["1983"] if query == "q=198.51.100" else [], query)
        self.assertEqual([item["remote"] for item in await self.items("q=wireless", "operator", nodes=[EVENT])], ["1983"])
        # Searching by the fields everyone sees still finds other nodes' sessions.
        self.assertEqual([item["remote"] for item in await self.items(f"q={OUTSIDE}", "operator", nodes=[EVENT])], [OUTSIDE])

    async def test_a_node_limited_operators_csv_blanks_other_nodes_private_fields(self):
        response = await self.get("", "operator", path="/api/sessions.csv", nodes=[EVENT])
        text = await response.text()
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0][-2:], ["ip", "isp"])
        found = {row[rows[0].index("node")]: (row[rows[0].index("ip")], row[rows[0].index("isp")]) for row in rows[1:]}
        self.assertEqual(found, {OUTSIDE: ("", ""), "1982": ("", ""), "1983": ("198.51.100.32", "Demo Wireless")})
        self.assertNotIn("198.51.100.30", text)

    async def test_an_admin_limited_to_nodes_still_sees_every_row(self):
        found = {item["remote"]: item.get("ip") for item in await self.items("", "admin", nodes=[EVENT])}
        self.assertEqual(found, {OUTSIDE: "198.51.100.30", "1982": "198.51.100.31", "1983": "198.51.100.32"})

    async def test_off_says_so(self):
        self.engine.sessions = None
        response = await self.get()
        self.assertEqual(await response.json(), {"enabled": False, "items": []})
        self.assertEqual((await self.get(path="/api/sessions.csv")).status, 404)


if __name__ == "__main__":
    unittest.main()
