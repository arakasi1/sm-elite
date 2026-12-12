"""import-archive (fork feature): app_rpt's activity logs into the daily totals, connection history and Last heard,
and renaming a node's history, checked through the HTTP app."""

import asyncio
import contextlib
import io
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from smelite.__main__ import main
from smelite.archive import HISTORY_DB, RENAMED, SESSIONS_DB, TOTALS_DB, hold_for_service
from smelite.auth import AuthStore
from smelite.config import load_settings
from smelite.history import LOCAL, LOCAL_DESC, HistoryStore, Keyup
from smelite.monitor import Engine
from smelite.server import heard as heard_api
from smelite.server import sessions_list as sessions_api
from smelite.server import forwarded, guard, headers
from smelite.server import totals as totals_api
from smelite.sessions import SessionStore
from smelite.totals import TotalsStore

HUB, RIDGE, MESA = "1993", "1990", "1991"

NETWORK_NODES = f"""
[{HUB}]
host = hub.demo.invalid
user = demo
pass =
role = hub
label = Hub

[{RIDGE}]
host = ridge.demo.invalid
user = demo
pass =
role = repeater
label = Ridge Hill

[{MESA}]
host = mesa.demo.invalid
user = demo
pass =
role = repeater
label = Mesa Peak
"""

STOCK_NODES = """
[1998]
host = demo.invalid
user = demo
pass =

[1999]
host = demo.invalid
user = demo
pass =
"""


class ImportCase(unittest.IsolatedAsyncioTestCase):
    """A scratch site (config, data folder and archive folder); the import runs through the command line."""

    nodes = NETWORK_NODES
    extra = ""
    # Kept long enough that the fixed days below are never too old to import.
    keep_days = 3650

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.archive = root / "archive"
        self.data = root / "data"
        self.config = root / "smelite.ini"
        self.config.write_text(
            "[server]\ndata_dir = data\n\n[nodes]\nfile = nodes.ini\n\n[history]\ntimezone = America/Denver\n"
            f"keep_days = {self.keep_days}\n"
            + self.extra,
            encoding="utf-8",
        )
        (root / "nodes.ini").write_text(self.nodes, encoding="utf-8")
        # Today's allowlists come over AMI; here they are whatever a test puts in self.allowlist.
        self.allowlist = set()
        self.unread = []
        patcher = mock.patch("smelite.archive.read_allowlists",
                             side_effect=lambda settings, nodes: (set(self.allowlist), list(self.unread)))
        self.allowlists_patch = patcher
        self.read_allowlists = patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def log(self, node, day, *lines):
        """Append lines to ``<archive>/<node>/<day>.txt``, as app_rpt writes them."""
        folder = self.archive / node
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{day}.txt").open("a", encoding="utf-8") as handle:
            handle.writelines(f"{line}\n" for line in lines)

    def run_import(self, *options):
        """Run the command; its exit code and what it printed."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(["import-archive", str(self.archive), "--config", str(self.config), *options])
            except SystemExit as exc:  # argparse refusing an option
                code = exc.code
        return code, out.getvalue() + err.getvalue()

    async def totals(self, first, last, by="day"):
        """``GET /api/totals`` from an app built on the data folder, as the service would build it."""
        settings = load_settings(self.config)
        history = HistoryStore(settings.data_dir / "history.db")
        store = TotalsStore(settings.data_dir / "totals.db")
        try:
            app = web.Application()
            app["engine"] = Engine(settings, auth=None, directory=None, history=history, totals=store)
            app.router.add_get("/api/totals", totals_api)
            async with TestClient(TestServer(app)) as client:
                response = await client.get(f"/api/totals?from={first}&to={last}&by={by}")
                body = await response.json()
                self.assertEqual(response.status, 200, body)
                return body
        finally:
            history.close()
            store.close()

    async def ask(self, path, public="limited", role=None):
        """``GET path`` from the real middlewares and handlers on the data folder, by someone not logged in or as
        ``role``: the status and the answer."""
        settings = load_settings(self.config)
        settings.public = public
        auth = AuthStore(settings.data_dir / "smelite.db")
        history = HistoryStore(settings.data_dir / HISTORY_DB, settings.history_days)
        totals = TotalsStore(settings.data_dir / TOTALS_DB)
        sessions = SessionStore(settings.data_dir / SESSIONS_DB, settings.sessions_days)
        try:
            cookie = {}
            if role is not None:
                auth.create_user(role, "long-password", role)
                cookie = {"Cookie": f"smelite={auth.create_session(auth.get_user(role))}"}
            app = web.Application(middlewares=[forwarded, headers, guard])
            app["engine"] = Engine(settings, auth=auth, directory=None, history=history, totals=totals, sessions=sessions)
            app.router.add_get("/api/totals", totals_api)
            app.router.add_get("/api/heard", heard_api)
            app.router.add_get("/api/sessions", sessions_api)
            async with TestClient(TestServer(app)) as client:
                response = await client.get(path, headers=cookie)
                return response.status, await response.json()
        finally:
            history.close()
            totals.close()
            sessions.close()
            auth.close()


class TotalsImportTests(ImportCase):
    async def test_repeater_key_ups_become_overs_kerchunks_and_talk_by_day(self):
        self.log(RIDGE, "20261202",
                 "20261202080000,STARTUP",
                 "20261202090000,RXKEY,MAIN",
                 "20261202090012,RXUNKEY,MAIN",
                 "20261202091000,RXKEY,MAIN",
                 "20261202091001,RXUNKEY,MAIN")
        self.log(RIDGE, "20261203",
                 "20261203100000,RXKEY,MAIN",
                 "20261203100005,RXUNKEY,MAIN")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        body = await self.totals("2026-12-02", "2026-12-03")
        days = [period["nodes"][RIDGE] for period in body["periods"]]
        self.assertEqual([(day["keyups"], day["kerchunks"], day["talk_seconds"]) for day in days],
                         [(2, 1, 13.0), (1, 0, 5.0)])

    async def test_a_hubs_own_key_ups_count_but_only_a_repeater_kerchunks(self):
        self.log(HUB, "20261202", "20261202090000,RXKEY,MAIN", "20261202090001,RXUNKEY,MAIN")
        self.log(MESA, "20261202", "20261202090000,RXKEY,MAIN", "20261202090001,RXUNKEY,MAIN")
        self.assertEqual(self.run_import()[0], 0)
        nodes = (await self.totals("2026-12-02", "2026-12-02"))["total"]
        self.assertEqual((nodes[HUB]["keyups"], nodes[HUB]["kerchunks"]), (1, 0))
        self.assertEqual((nodes[MESA]["keyups"], nodes[MESA]["kerchunks"]), (1, 1))

    async def test_imported_totals_reach_a_logged_in_viewer_and_someone_not_logged_in_with_limited(self):
        self.log(RIDGE, "20261202", "20261202090000,RXKEY,MAIN", "20261202090005,RXUNKEY,MAIN")
        self.assertEqual(self.run_import()[0], 0)
        path = "/api/totals?from=2026-12-02&to=2026-12-02"
        for role in (None, "viewer"):
            status, body = await self.ask(path, role=role)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["total"][RIDGE]["keyups"], 1, role)

    async def test_link_key_ups_and_other_events_are_not_the_nodes_own(self):
        self.log(HUB, "20261202",
                 "20261202090000,RXKEY,1981",
                 "20261202090030,RXUNKEY,1981",
                 "20261202090100,RXKEY,N0APP",
                 "20261202090110,RXUNKEY(T),N0APP",
                 "20261202090200,TXKEY,MAIN",
                 "20261202090210,TXUNKEY,MAIN",
                 "20261202090300,LINKTRX,1981",
                 "20261202090400,DTMF,MAIN,5",
                 "20261202090500,TELEMETRY,1993,CONNECTED,1981")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn("events not imported (DTMF 1, TELEMETRY 1)", output)
        nodes = (await self.totals("2026-12-02", "2026-12-02"))["total"]
        self.assertEqual((nodes[HUB]["keyups"], nodes[HUB]["talk_seconds"]), (0, 0))

    async def test_a_key_up_over_midnight_counts_on_the_day_it_started(self):
        self.log(RIDGE, "20261202", "20261202235950,RXKEY,MAIN")
        self.log(RIDGE, "20261203", "20261203000010,RXUNKEY,MAIN")
        self.assertEqual(self.run_import()[0], 0)
        body = await self.totals("2026-12-02", "2026-12-03")
        self.assertEqual([period["nodes"][RIDGE]["talk_seconds"] for period in body["periods"]], [20.0, 0])

    async def test_broken_lines_and_unpaired_key_ups_are_skipped_and_counted(self):
        self.log(RIDGE, "20261202",
                 "20261202090000,RXKEY,MAIN",
                 "garbage",
                 "20261302090000,RXKEY,MAIN",
                 "20261202090005,RXUNKEY,MAIN",
                 "20261202090100,RXUNKEY,MAIN",
                 "20261202090200,RXKEY,MAIN",
                 "20261202090300,STARTUP",
                 "20261202090400,RXKEY,MAIN",
                 "20261202090401,RXKEY,MAIN",
                 "20261202090404,RXUNKEY,MAIN",
                 "20261202090500,RXKEY,MAIN")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn("Skipped 2 broken lines.", output)
        self.assertIn("1 key-up cut off by a restart (STARTUP), 1 key-up still open where the logs end, "
                      "1 key-up repeated before an unkey, 1 unkey with no key-up", output)
        nodes = (await self.totals("2026-12-02", "2026-12-02"))["total"]
        self.assertEqual((nodes[RIDGE]["keyups"], nodes[RIDGE]["talk_seconds"]), (2, 9.0))


class OnlyEarlierDaysTests(ImportCase):
    async def test_only_days_before_each_nodes_first_record_are_filled(self):
        store = TotalsStore(self.data / "totals.db")
        store.add({("2026-12-03", RIDGE, "keyups"): 4, ("2026-12-03", RIDGE, "tx_seconds"): 30.0})
        store.close()
        for day in ("20261202", "20261203", "20261204"):
            self.log(RIDGE, day, f"{day}090000,RXKEY,MAIN", f"{day}090005,RXUNKEY,MAIN")
            self.log(MESA, day, f"{day}090000,RXKEY,MAIN", f"{day}090005,RXUNKEY,MAIN")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn(f"{RIDGE}: 2 days left alone: on or after its first record (2026-12-03)", output)
        body = await self.totals("2026-12-02", "2026-12-04")
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in body["periods"]], [1, 4, 0])
        # A node with no records of its own gets every day.
        self.assertEqual([period["nodes"][MESA]["keyups"] for period in body["periods"]], [1, 1, 1])

    async def test_the_first_record_is_the_first_key_up_day_not_an_earlier_session_count(self):
        # A link up for days when the service started counts its session on the day it connected.
        store = TotalsStore(self.data / "totals.db")
        store.add({("2026-12-01", RIDGE, "sessions_visitor"): 1, ("2026-12-04", RIDGE, "keyups"): 4})
        store.close()
        for day in ("20261202", "20261203", "20261204"):
            self.log(RIDGE, day, f"{day}090000,RXKEY,MAIN", f"{day}090005,RXUNKEY,MAIN")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn(f"{RIDGE}: 1 day left alone: on or after its first record (2026-12-04)", output)
        body = await self.totals("2026-12-02", "2026-12-04")
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in body["periods"]], [1, 1, 4])

    async def test_running_it_again_changes_nothing(self):
        self.log(RIDGE, "20261202", "20261202090000,RXKEY,MAIN", "20261202090005,RXUNKEY,MAIN")
        self.assertEqual(self.run_import()[0], 0)
        before = await self.totals("2026-12-01", "2026-12-03")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertEqual(await self.totals("2026-12-01", "2026-12-03"), before)
        self.assertEqual(before["total"][RIDGE]["keyups"], 1)

    async def test_today_is_left_to_the_service(self):
        today = datetime.now(ZoneInfo("America/Denver"))
        stamp = today.strftime("%Y%m%d")
        self.log(RIDGE, stamp, f"{stamp}000000,RXKEY,MAIN", f"{stamp}000005,RXUNKEY,MAIN")
        self.assertEqual(self.run_import()[0], 0)
        day = today.date().isoformat()
        self.assertEqual((await self.totals(day, day))["total"][RIDGE]["keyups"], 0)

    async def test_a_dry_run_reports_the_counts_and_writes_nothing(self):
        self.log(RIDGE, "20261202",
                 "20261202090000,RXKEY,MAIN", "20261202090012,RXUNKEY,MAIN",
                 "20261202091000,RXKEY,MAIN", "20261202091001,RXUNKEY,MAIN")
        code, output = self.run_import("--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn(f"{RIDGE}: 2026-12-02 to 2026-12-02 (1 day): 2 key-ups (1 kerchunk), 0:00:13 talk", output)
        self.assertIn("Dry run: nothing written.", output)
        self.assertFalse((self.data / "totals.db").exists())
        self.assertEqual((await self.totals("2026-12-02", "2026-12-02"))["total"][RIDGE]["keyups"], 0)


class NumberMapTests(ImportCase):
    async def test_a_renumbered_nodes_old_days_land_on_its_new_number(self):
        # Until 2026-12-03 Ridge Hill was 1980; from 2026-12-04 1980 is someone else's node.
        for day in ("20261202", "20261203", "20261204"):
            self.log("1980", day, f"{day}090000,RXKEY,MAIN", f"{day}090005,RXUNKEY,MAIN")
        code, output = self.run_import("--map", f"1980={RIDGE},..2026-12-03")
        self.assertEqual(code, 0, output)
        self.assertIn("Not on this dashboard, so left out: 1980 (1 key-up).", output)
        body = await self.totals("2026-12-02", "2026-12-04")
        self.assertEqual([period["nodes"][RIDGE]["keyups"] for period in body["periods"]], [1, 1, 0])

    async def test_two_numbers_swapped_on_a_day(self):
        # From 2026-12-03 the repeaters swapped numbers; their logs before then are each other's.
        for node in (RIDGE, MESA):
            self.log(node, "20261202", "20261202090000,RXKEY,MAIN", f"20261202090{node[-1]}00,RXUNKEY,MAIN")
        code, output = self.run_import("--map", f"{RIDGE}={MESA},..2026-12-02", "--map", f"{MESA}={RIDGE},..2026-12-02")
        self.assertEqual(code, 0, output)
        nodes = (await self.totals("2026-12-02", "2026-12-02"))["total"]
        self.assertEqual((nodes[RIDGE]["talk_seconds"], nodes[MESA]["talk_seconds"]), (60.0, 0))

    async def test_bad_or_overlapping_maps_are_refused(self):
        self.log("1980", "20261202", "20261202090000,RXKEY,MAIN", "20261202090005,RXUNKEY,MAIN")
        for options in (["--map", "1980"], ["--map", "1980=1980"], ["--map", "1980=1990,2026-12-09..2026-12-01"],
                        ["--map", "1980=1990,soon..later"],
                        ["--map", "1980=1990,..2026-12-05", "--map", "1980=1991,2026-12-05.."]):
            with self.subTest(options=options):
                self.assertEqual(self.run_import(*options)[0], 2)
        self.assertFalse((self.data / "totals.db").exists())


class StockSiteTests(ImportCase):
    nodes = STOCK_NODES

    async def test_without_roles_any_nodes_short_key_up_is_a_kerchunk(self):
        self.log("1998", "20261202", "20261202090000,RXKEY,MAIN", "20261202090001,RXUNKEY,MAIN")
        self.log("1999", "20261202", "20261202090000,RXKEY,MAIN", "20261202090009,RXUNKEY,MAIN")
        self.assertEqual(self.run_import()[0], 0)
        nodes = (await self.totals("2026-12-02", "2026-12-02"))["total"]
        self.assertEqual(nodes["1998"], {"keyups": 1, "kerchunks": 1, "talk_seconds": 1.0, "tx_seconds": 0})
        self.assertEqual(nodes["1999"], {"keyups": 1, "kerchunks": 0, "talk_seconds": 9.0, "tx_seconds": 0})


class StoreLockTests(ImportCase):
    async def test_refused_while_the_service_holds_the_stores(self):
        self.log(RIDGE, "20261202", "20261202090000,RXKEY,MAIN", "20261202090005,RXUNKEY,MAIN")
        self.data.mkdir()
        held = hold_for_service(self.data)
        try:
            code, output = self.run_import()
            self.assertEqual(code, 1)
            self.assertIn("stop the service", output)
            # A dry run only reads, so it may run beside the service.
            self.assertEqual(self.run_import("--dry-run")[0], 0)
        finally:
            os.close(held)
        self.assertEqual((await self.totals("2026-12-02", "2026-12-02"))["total"][RIDGE]["keyups"], 0)
        self.assertEqual(self.run_import()[0], 0)
        self.assertEqual((await self.totals("2026-12-02", "2026-12-02"))["total"][RIDGE]["keyups"], 1)

    async def test_the_running_service_holds_the_stores(self):
        self.log(RIDGE, "20261202", "20261202090000,RXKEY,MAIN", "20261202090005,RXUNKEY,MAIN")
        seen = []
        with mock.patch("smelite.__main__.web.run_app", side_effect=lambda *args, **kwargs: seen.append(self.run_import())):
            main(["--config", str(self.config)])
        self.assertEqual(seen[0][0], 1, seen)
        self.assertIn("stop the service", seen[0][1])

    async def test_a_data_folder_that_cant_be_made_is_refused_in_a_line(self):
        self.log(RIDGE, "20261202", "20261202090000,RXKEY,MAIN", "20261202090005,RXUNKEY,MAIN")
        # A file where the data folder's parent should be.
        (self.config.parent / "blocked").write_text("", encoding="utf-8")
        self.config.write_text(self.config.read_text(encoding="utf-8").replace("data_dir = data", "data_dir = blocked/data"),
                               encoding="utf-8")
        code, output = self.run_import()
        self.assertEqual(code, 1, output)
        self.assertIn("blocked/data", output)
        self.assertNotIn("Traceback", output)

    def test_a_folder_that_cant_be_locked_never_stops_the_service(self):
        with self.assertLogs("smelite.archive", "WARNING"):
            self.assertIsNone(hold_for_service(self.data / "missing"))


# Mesa Peak, renumbered from 1991 to 1992: both numbers are in the config, so "nothing under the old" shows.
RENUMBERED = "1992"
RENAME_NODES = NETWORK_NODES + f"""
[{RENUMBERED}]
host = mesa.demo.invalid
user = demo
pass =
role = repeater
label = Mesa Peak
"""
DAY = "2026-12-02"
AT = datetime(2026, 12, 2, 9, 0, tzinfo=ZoneInfo("America/Denver")).timestamp()


class RenameCase(ImportCase):
    """Records under Mesa Peak's old number, put there through the stores' own write paths."""

    nodes = RENAME_NODES
    extra = "\n[sessions]\nenabled = yes\n"

    def seed(self, node=MESA, day=DAY, at=AT, **amounts):
        """Mesa's records for one day: totals, its own key-up heard on the hub, and a link each way."""
        totals = TotalsStore(self.data / "totals.db")
        totals.add({(day, node, metric): value
                    for metric, value in {"keyups": 3, "talk_seconds": 20.0, "qsos": 1, **amounts}.items()})
        totals.raise_to({(day, HUB, "qso_longest_seconds"): 90.0})
        totals.close()
        history = HistoryStore(self.data / "history.db")
        history.add(Keyup(node=node, source=LOCAL, desc=LOCAL_DESC, started=at, ended=at + 10))
        history.add(Keyup(node=HUB, source=node, desc="Mesa Peak", started=at + 0.5, ended=at + 10))
        history.close()
        sessions = SessionStore(self.data / "sessions.db")
        closed = sessions.insert(node, "1981", "Visitor", None, "visitor", "IN", at, at)
        sessions.close_session(closed, at + 600)
        sessions.insert(HUB, node, "Mesa Peak", None, "club", "OUT", at, at + 3600)
        sessions.close()

    def rename(self, *options):
        """Run ``import-archive --rename``; its exit code and what it printed."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(["import-archive", "--config", str(self.config), *options])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue() + err.getvalue()

    async def served(self, node):
        """What an app built on the data folder serves for ``node``: its day's totals, Last heard and sessions."""
        settings = load_settings(self.config)
        history = HistoryStore(settings.data_dir / "history.db")
        totals = TotalsStore(settings.data_dir / "totals.db")
        sessions = SessionStore(settings.data_dir / "sessions.db")

        @web.middleware
        async def visitor(request, handler):
            request["user"] = None
            return await handler(request)

        try:
            app = web.Application(middlewares=[visitor])
            app["engine"] = Engine(settings, auth=None, directory=None, history=history, totals=totals, sessions=sessions)
            app.router.add_get("/api/totals", totals_api)
            app.router.add_get("/api/heard", heard_api)
            app.router.add_get("/api/sessions", sessions_api)
            async with TestClient(TestServer(app)) as client:
                found = {}
                for name, path in (("totals", f"/api/totals?from={DAY}&to={DAY}&nodes={node}"),
                                   ("heard", f"/api/heard?nodes={node}"), ("sessions", "/api/sessions")):
                    response = await client.get(path)
                    found[name] = await response.json()
                    self.assertEqual(response.status, 200, found[name])
            return {
                "totals": found["totals"]["total"][node],
                "heard": [(item["node"], item["heard_on"]) for item in found["heard"]["items"]],
                "sessions": sorted((item["node"], item["remote"], item["active"]) for item in found["sessions"]["items"]
                                   if node in (item["node"], item["remote"])),
            }
        finally:
            history.close()
            totals.close()
            sessions.close()


class RenameTests(RenameCase):
    async def test_a_renamed_nodes_history_reaches_each_client_as_limited_allows(self):
        self.seed()
        self.assertEqual(self.rename("--rename", f"{MESA}={RENUMBERED}")[0], 0)
        status, heard = await self.ask(f"/api/heard?nodes={RENUMBERED}")
        self.assertEqual(status, 200, heard)
        self.assertEqual([(item["node"], item["heard_on"]) for item in heard["items"]], [(RENUMBERED, [RENUMBERED, HUB])])
        # Connection history needs a login with limited; a viewer gets the renamed sessions.
        self.assertEqual((await self.ask("/api/sessions"))[0], 401)
        status, body = await self.ask("/api/sessions", role="viewer")
        self.assertEqual(status, 200, body)
        self.assertEqual(sorted((item["node"], item["remote"]) for item in body["items"]),
                         [(RENUMBERED, "1981"), (HUB, RENUMBERED)])

    async def test_the_old_numbers_history_is_served_under_the_new_one(self):
        self.seed()
        before = await self.served(MESA)
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}")
        self.assertEqual(code, 0, output)
        after = await self.served(RENUMBERED)
        self.assertEqual((after["totals"]["keyups"], after["totals"]["talk_seconds"], after["totals"]["qsos"]), (3, 20.0, 1))
        self.assertEqual(after["totals"], before["totals"])
        # Its own key-up, heard on the hub too.
        self.assertEqual(after["heard"], [(RENUMBERED, [RENUMBERED, HUB])])
        # Sessions on it, and the hub's link to it, which was open under the old number and ends there.
        self.assertEqual(before["sessions"], [(MESA, "1981", False), (HUB, MESA, True)])
        self.assertEqual(after["sessions"], [(RENUMBERED, "1981", False), (HUB, RENUMBERED, False)])
        old = await self.served(MESA)
        self.assertEqual((old["totals"]["keyups"], old["totals"]["qsos"], old["heard"], old["sessions"]), (0, 0, [], []))

    async def test_refused_when_the_new_number_has_records_unless_told_to_merge(self):
        self.seed()
        # The service already ran a day under the new number.
        self.seed(RENUMBERED, "2026-12-03", AT + 86400, keyups=2, talk_seconds=5.0, qsos=0)
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}")
        self.assertEqual(code, 1, output)
        self.assertIn(f"{RENUMBERED} already has records", output)
        self.assertIn("give --merge", output)
        self.assertEqual((await self.served(MESA))["totals"]["keyups"], 3)
        self.assertEqual((await self.served(RENUMBERED))["totals"]["keyups"], 0)

    async def test_a_merge_adds_the_history_to_the_new_numbers_and_reports_the_shared_days(self):
        # Renumbered mid-day: both numbers have records on the same day.
        self.seed(MESA, qso_longest_seconds=40.0, outside_talkers=2)
        self.seed(RENUMBERED, keyups=2, talk_seconds=5.0, qsos=1, qso_longest_seconds=70.0, outside_talkers=1)
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}", "--merge")
        self.assertEqual(code, 0, output)
        self.assertIn(f"Merge: daily totals on 1 day both numbers have ({DAY})", output)
        served = await self.served(RENUMBERED)
        self.assertEqual((served["totals"]["keyups"], served["totals"]["talk_seconds"], served["totals"]["qsos"]),
                         (5, 25.0, 2))
        body = await self.totals(DAY, DAY)
        self.assertEqual(body["periods"][0]["nodes"][RENUMBERED]["keyups"], 5)
        self.assertEqual(len(served["heard"]), 2)
        self.assertEqual(len(served["sessions"]), 4)
        old = await self.served(MESA)
        self.assertEqual((old["totals"]["keyups"], old["heard"], old["sessions"]), (0, [], []))

    async def test_a_dry_run_reports_the_rows_it_would_move_and_writes_nothing(self):
        self.seed()
        files = {path.name: path.read_bytes() for path in self.data.iterdir()}
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}", "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn(f"Daily totals: 3 values on {MESA} (1 day, {DAY} to {DAY};", output)
        self.assertIn(f"Last heard: 1 key-up on {MESA}, 1 key-up from {MESA} heard on other nodes.", output)
        self.assertIn(f"Connection history: 1 session on {MESA}, 1 session of {MESA} linked into other nodes.", output)
        self.assertIn(f"1 session still open under {MESA}", output)
        self.assertIn("Dry run: nothing written.", output)
        self.assertEqual({path.name: path.read_bytes() for path in self.data.iterdir()}, files)
        self.assertEqual((await self.served(RENUMBERED))["totals"]["keyups"], 0)

    async def test_a_dry_run_of_a_refused_rename_says_so(self):
        self.seed()
        self.seed(RENUMBERED, "2026-12-03", AT + 86400)
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}", "--dry-run")
        self.assertEqual(code, 1, output)
        self.assertIn("give --merge", output)

    async def test_running_it_again_changes_nothing(self):
        self.seed()
        self.assertEqual(self.rename("--rename", f"{MESA}={RENUMBERED}")[0], 0)
        before = await self.served(RENUMBERED)
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}")
        self.assertEqual(code, 0, output)
        self.assertIn(f"Nothing to move: no records under {MESA}.", output)
        self.assertEqual(await self.served(RENUMBERED), before)

    async def test_logs_imported_after_a_rename_fill_the_new_numbers_earlier_days(self):
        self.seed()
        self.assertEqual(self.rename("--rename", f"{MESA}={RENUMBERED}")[0], 0)
        for day in ("20261201", "20261202"):
            self.log(MESA, day, f"{day}090000,RXKEY,MAIN", f"{day}090005,RXUNKEY,MAIN")
        code, output = self.run_import("--map", f"{MESA}={RENUMBERED}")
        self.assertEqual(code, 0, output)
        body = await self.totals("2026-12-01", DAY)
        # The day before its first record is filled; the renamed day is left as it was.
        self.assertEqual([period["nodes"][RENUMBERED]["keyups"] for period in body["periods"]], [1, 3])

    async def test_refused_while_the_service_holds_the_stores(self):
        self.seed()
        held = hold_for_service(self.data)
        try:
            code, output = self.rename("--rename", f"{MESA}={RENUMBERED}")
            self.assertEqual(code, 1)
            self.assertIn("stop the service", output)
            # A dry run only reads, so it may run beside the service.
            self.assertEqual(self.rename("--rename", f"{MESA}={RENUMBERED}", "--dry-run")[0], 0)
        finally:
            os.close(held)
        self.assertEqual((await self.served(MESA))["totals"]["keyups"], 3)

    async def test_bad_options_are_refused(self):
        self.seed()
        self.archive.mkdir()
        for options in (["--rename", f"{MESA}"], ["--rename", f"{MESA}={MESA}"], ["--rename", f"{MESA}=N0APP"],
                        ["--rename", f"{MESA}={RENUMBERED},..2026-12-03"], ["--merge", str(self.archive)],
                        ["--rename", f"{MESA}={RENUMBERED}", str(self.archive)],
                        ["--rename", f"{MESA}={RENUMBERED}", "--map", f"1980={RIDGE}"], []):
            with self.subTest(options=options):
                self.assertEqual(self.rename(*options)[0], 2)
        self.assertEqual((await self.served(MESA))["totals"]["keyups"], 3)

    async def test_a_new_number_the_dashboard_doesnt_watch_is_named_in_the_report(self):
        self.seed()
        code, output = self.rename("--rename", f"{MESA}=1995")
        self.assertEqual(code, 0, output)
        self.assertIn("1995 isn't one of this dashboard's nodes", output)
        self.assertEqual((await self.served(MESA))["totals"]["keyups"], 0)

    async def test_nothing_to_move_on_a_fresh_data_folder(self):
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}")
        self.assertEqual(code, 0, output)
        self.assertIn(f"Nothing to move: no records under {MESA}.", output)
        self.assertEqual(sorted(path.name for path in self.data.iterdir()), [])


class HubRenameTests(RenameCase):
    """The hub renumbered from 1993 to 1994."""

    nodes = RENAME_NODES + "\n[1994]\nhost = hub.demo.invalid\nuser = demo\npass =\nrole = hub\nlabel = Hub\n"

    async def test_a_merge_keeps_the_higher_of_each_days_highs(self):
        totals = TotalsStore(self.data / "totals.db")
        for node, (longest, talkers) in ((HUB, (40.0, 2)), ("1994", (70.0, 1))):
            totals.add({(DAY, node, "qsos"): 1, (DAY, node, "transmissions"): 4})
            totals.raise_to({(DAY, node, "qso_longest_seconds"): longest, (DAY, node, "outside_talkers"): talkers})
        totals.close()
        code, output = self.rename("--rename", f"{HUB}=1994", "--merge")
        self.assertEqual(code, 0, output)
        served = (await self.served("1994"))["totals"]
        self.assertEqual({metric: served[metric] for metric in ("qsos", "transmissions", "qso_longest_seconds",
                                                                 "outside_talkers_peak")},
                         {"qsos": 2, "transmissions": 8, "qso_longest_seconds": 70.0, "outside_talkers_peak": 2})
        self.assertEqual((await self.served(HUB))["totals"]["qsos"], 0)

    async def test_the_nets_move_with_the_hub_and_its_repeaters(self):
        # Fork feature (nets): each QSO's length is kept per node, so a net is told apart after the rename too.
        totals = TotalsStore(self.data / "totals.db")
        totals.add({(DAY, HUB, "qsos"): 2, (DAY, MESA, "qsos"): 1})
        totals.raise_lengths({(DAY, HUB, AT, HUB): 3600.0, (DAY, HUB, AT, MESA): 3600.0,
                              (DAY, HUB, AT + 7200, HUB): 60.0})
        totals.close()
        for old, new in ((HUB, "1994"), (MESA, RENUMBERED)):
            code, output = self.rename("--rename", f"{old}={new}")
            self.assertEqual(code, 0, output)
        served = {node: (await self.served(node))["totals"] for node in ("1994", RENUMBERED, HUB)}
        self.assertEqual((served["1994"]["qsos"], served["1994"]["nets"]), (1, 1))
        self.assertEqual((served[RENUMBERED]["qsos"], served[RENUMBERED]["nets"]), (0, 1))
        self.assertEqual(served[HUB]["nets"], 0)

    async def test_a_merge_keeps_the_longer_length_of_a_qso_both_numbers_hold(self):
        # Fork feature (nets): the same QSO under both numbers is one QSO, as long as the longer says.
        totals = TotalsStore(self.data / "totals.db")
        for node, seconds in ((MESA, 60.0), (RENUMBERED, 3600.0)):
            totals.add({(DAY, node, "qsos"): 1})
            totals.raise_lengths({(DAY, HUB, AT, node): seconds})
        totals.close()
        code, output = self.rename("--rename", f"{MESA}={RENUMBERED}", "--merge")
        self.assertEqual(code, 0, output)
        self.assertEqual((await self.served(RENUMBERED))["totals"]["nets"], 1)
        self.assertEqual((await self.served(MESA))["totals"]["nets"], 0)

    async def test_a_merge_of_two_hub_numbers_keeps_the_longer_length_whichever_holds_it(self):
        totals = TotalsStore(self.data / "totals.db")
        for node, seconds in ((HUB, 3600.0), ("1994", 60.0)):
            totals.add({(DAY, node, "qsos"): 1})
            totals.raise_lengths({(DAY, node, AT, node): seconds})
        totals.close()
        code, output = self.rename("--rename", f"{HUB}=1994", "--merge")
        self.assertEqual(code, 0, output)
        self.assertEqual((await self.served("1994"))["totals"]["nets"], 1)


class StockSiteRenameTests(RenameCase):
    """A site with no roles: the same rename, on the stock demo's numbers."""

    nodes = STOCK_NODES + "\n[1996]\nhost = demo.invalid\nuser = demo\npass =\n"

    async def test_a_site_without_roles_renames_the_same_way(self):
        totals = TotalsStore(self.data / "totals.db")
        totals.add({(DAY, "1999", "keyups"): 4, (DAY, "1999", "talk_seconds"): 12.0})
        totals.close()
        history = HistoryStore(self.data / "history.db")
        history.add(Keyup(node="1999", source=LOCAL, desc=LOCAL_DESC, started=AT, ended=AT + 3))
        history.close()
        code, output = self.rename("--rename", "1999=1996")
        self.assertEqual(code, 0, output)
        served = await self.served("1996")
        self.assertEqual((served["totals"]["keyups"], served["totals"]["talk_seconds"]), (4, 12.0))
        self.assertEqual(served["heard"], [("1996", ["1996"])])
        old = await self.served("1999")
        self.assertEqual((old["totals"]["keyups"], old["heard"]), (0, []))


class RenamedColumnsTests(unittest.TestCase):
    """A rename moves every column of node numbers in the stores; a column it doesn't list would keep the old number."""

    NODE_COLUMNS = {"node", "source", "remote", "target", "hub"}

    def test_every_node_number_column_in_the_stores_is_one_a_rename_moves(self):
        found = set()
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            # The stores make their tables as the service does.
            for store in (HistoryStore(data / HISTORY_DB), TotalsStore(data / TOTALS_DB), SessionStore(data / SESSIONS_DB)):
                store.close()
            for file in (HISTORY_DB, TOTALS_DB, SESSIONS_DB):
                with contextlib.closing(sqlite3.connect(data / file)) as db:
                    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
                        found |= {(file, table, row[1]) for row in db.execute(f"PRAGMA table_info({table})")
                                  if row[1] in self.NODE_COLUMNS}
        # The old number's air-time reading is deleted rather than moved: the new number's counters are its own.
        dropped = {(TOTALS_DB, "airtime", "node")}
        self.assertLessEqual(dropped, found)
        self.assertEqual(found - dropped, {(spec.file, spec.table, spec.column) for spec in RENAMED})


# Connection history and Last heard (arakasi1/sm-elite#80): outside nodes, a partner's hub, and when each line is.
OUTSIDER, NET, MEMBER_NODE, APP = "1981", "1982", "1984", "N0APP"
PARTNER_HUB = "1997"
HISTORY_NODES = NETWORK_NODES + f"""
[{PARTNER_HUB}]
host = vra.demo.invalid
user = demo
pass =
role = hub
operator = VRA
label = Valley Hub
"""


def at(stamp):
    """The instant of a log stamp (YYYYMMDDHHMMSS) in the logs' zone."""
    return datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=ZoneInfo("America/Denver")).timestamp()


class HistoryImportCase(ImportCase):
    """A site with connection history on; what an app built on the data folder serves after an import."""

    nodes = HISTORY_NODES
    @property
    def extra(self):
        return f"\n[sessions]\nenabled = yes\nkeep_days = {self.keep_days}\n"

    async def served(self, day="2026-12-02"):
        """Every session, Last heard and the day's totals, as an app built on the data folder serves them."""
        settings = load_settings(self.config)
        history = HistoryStore(settings.data_dir / "history.db", settings.history_days)
        totals = TotalsStore(settings.data_dir / "totals.db")
        sessions = SessionStore(settings.data_dir / "sessions.db", settings.sessions_days)

        @web.middleware
        async def visitor(request, handler):
            request["user"] = None
            return await handler(request)

        try:
            app = web.Application(middlewares=[visitor])
            app["engine"] = Engine(settings, auth=None, directory=None, history=history, totals=totals, sessions=sessions)
            app.router.add_get("/api/totals", totals_api)
            app.router.add_get("/api/heard", heard_api)
            app.router.add_get("/api/sessions", sessions_api)
            async with TestClient(TestServer(app)) as client:
                found = {}
                for name, path in (("totals", f"/api/totals?from={day}&to={day}"), ("heard", "/api/heard?limit=500"),
                                   ("sessions", "/api/sessions")):
                    response = await client.get(path)
                    found[name] = await response.json()
                    self.assertEqual(response.status, 200, found[name])
            return found
        finally:
            history.close()
            totals.close()
            sessions.close()

    async def sessions(self):
        """Each served session as (node, remote, class, direction, connected, disconnected), oldest first."""
        items = (await self.served())["sessions"]["items"]
        return sorted((item["node"], item["remote"], item["class"], item["direction"], item["connected"],
                       item["disconnected"]) for item in items)


class SessionImportTests(HistoryImportCase):
    async def test_links_become_sessions_classed_by_direction_and_kept_once(self):
        self.allowlist = {MEMBER_NODE}
        self.log(HUB, "20261202",
                 "20261202080000,LINK,1990",
                 f"20261202090000,LINK,{OUTSIDER}",
                 f"20261202091000,LINKDISC,{OUTSIDER}",
                 f"20261202092000,LINKTRX,{NET}",
                 f"20261202093000,LINKDISC,{NET}",
                 f"20261202094000,LINK(P),{APP}",
                 f"20261202094500,LINKDISC,{APP}",
                 f"20261202095000,LINK,{MEMBER_NODE}",
                 f"20261202095500,LINKDISC,{MEMBER_NODE}",
                 f"20261202100000,LINKMONITOR,{MEMBER_NODE}",
                 f"20261202100500,LINKDISC,{MEMBER_NODE}",
                 f"20261202101000,LINK,{PARTNER_HUB}",
                 f"20261202101500,LINKDISC,{PARTNER_HUB}",
                 "20261202110000,LINKDISC,1990")
        # Ridge Hill's side of its link to the hub is the same link; it's kept once, on the hub.
        self.log(RIDGE, "20261202",
                 f"20261202080000,LINKTRX,{HUB}",
                 f"20261202120000,LINKTRX,{NET}",
                 f"20261202123000,LINKDISC,{NET}",
                 f"20261202110000,LINKDISC,{HUB}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertEqual(await self.sessions(), sorted([
            (RIDGE, NET, "linked", "OUT", at("20261202120000"), at("20261202123000")),
            (HUB, RIDGE, "club", "IN", at("20261202080000"), at("20261202110000")),
            (HUB, OUTSIDER, "visitor", "IN", at("20261202090000"), at("20261202091000")),
            (HUB, NET, "linked", "OUT", at("20261202092000"), at("20261202093000")),
            (HUB, MEMBER_NODE, "member", "IN", at("20261202095000"), at("20261202095500")),
            (HUB, MEMBER_NODE, "linked", "OUT", at("20261202100000"), at("20261202100500")),
            (HUB, PARTNER_HUB, "partner", "IN", at("20261202101000"), at("20261202101500")),
            (HUB, APP, "visitor", "IN", at("20261202094000"), at("20261202094500")),
        ]))

    async def test_a_sessions_key_ups_and_talk_time_and_its_class_on_the_stats_page(self):
        self.log(HUB, "20261202",
                 f"20261202090000,LINK,{OUTSIDER}",
                 f"20261202090100,RXKEY,{OUTSIDER}",
                 f"20261202090112,RXUNKEY,{OUTSIDER}",
                 f"20261202090200,RXKEY,{OUTSIDER}",
                 f"20261202090205,RXUNKEY(T),{OUTSIDER}",
                 f"20261202091000,LINKDISC,{OUTSIDER}",
                 f"20261202092000,LINKTRX,{NET}",
                 f"20261202093000,LINKDISC,{NET}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        served = await self.served()
        talk = {item["remote"]: (item["keyups"], item["talk_seconds"]) for item in served["sessions"]["items"]}
        self.assertEqual(talk, {OUTSIDER: (2, 17.0), NET: (0, 0)})
        hub = served["totals"]["total"][HUB]
        self.assertEqual((hub.get("sessions_visitor"), hub.get("sessions_linked"), hub.get("sessions_member")),
                         (1, 1, None))
        self.assertIn(f"{HUB}: 2026-12-02 to 2026-12-02 (1 day): 2 sessions (1 linked, 1 visitor)", output)

    async def test_imported_sessions_and_last_heard_reach_each_client_as_limited_allows(self):
        self.log(HUB, "20261202",
                 f"20261202090000,LINK,{OUTSIDER}",
                 f"20261202090100,RXKEY,{OUTSIDER}",
                 f"20261202090112,RXUNKEY,{OUTSIDER}",
                 f"20261202091000,LINKDISC,{OUTSIDER}")
        self.assertEqual(self.run_import()[0], 0)
        # Last heard, with the link's class, is open to someone not logged in with limited.
        status, heard = await self.ask(f"/api/heard?nodes={HUB}")
        self.assertEqual(status, 200, heard)
        self.assertEqual([(item["source"], item.get("class")) for item in heard["items"]], [(OUTSIDER, "visitor")])
        # Connection history needs a login.
        self.assertEqual((await self.ask("/api/sessions"))[0], 401)
        status, body = await self.ask("/api/sessions", role="viewer")
        self.assertEqual(status, 200, body)
        self.assertEqual([(item["node"], item["remote"], item["class"], item["keyups"]) for item in body["items"]],
                         [(HUB, OUTSIDER, "visitor", 1)])

    async def test_a_restart_ends_open_links_and_unpaired_links_are_counted_and_skipped(self):
        self.log(HUB, "20261202",
                 # Up since before the logs begin: its connect isn't logged.
                 f"20261202070000,LINKDISC,{NET}",
                 f"20261202080000,LINKFAIL,{OUTSIDER}",
                 f"20261202081000,LINKFAIL,{OUTSIDER}/telem",
                 f"20261202090000,LINK,{OUTSIDER}",
                 f"20261202091500,RXKEY,{OUTSIDER}",
                 # app_rpt logs no disconnect when Asterisk stops; the restart ends the link.
                 "20261202093000,STARTUP",
                 f"20261202100000,LINK,{MEMBER_NODE}",
                 # A second connect while it's up is the same link.
                 f"20261202100500,LINK,{MEMBER_NODE}",
                 f"20261202101000,LINKDISC,{MEMBER_NODE}",
                 f"20261202110000,LINKTRX,{NET}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertEqual(await self.sessions(), [
            (HUB, OUTSIDER, "visitor", "IN", at("20261202090000"), at("20261202093000")),
            (HUB, MEMBER_NODE, "visitor", "IN", at("20261202100000"), at("20261202101000")),
        ])
        self.assertIn("Not imported: 2 links that never connected (LINKFAIL), 1 disconnect with no connect logged"
                      " before it, 1 link still up where the logs end.", output)
        self.assertIn("1 link still up at a restart (STARTUP): each ends at the restart.", output)

    async def test_only_days_before_the_nodes_first_session_and_a_rerun_changes_nothing(self):
        store = SessionStore(self.data / "sessions.db")
        live = store.insert(HUB, OUTSIDER, "Visitor", "192.0.2.1", "visitor", "IN", at("20261203090000"),
                            at("20261203090000"))
        store.close_session(live, at("20261203091000"))
        store.close()
        for day in ("20261202", "20261203"):
            self.log(HUB, day, f"{day}080000,LINK,{OUTSIDER}", f"{day}081000,LINKDISC,{OUTSIDER}")
            self.log(MESA, day, f"{day}080000,LINK,{OUTSIDER}", f"{day}081000,LINKDISC,{OUTSIDER}")
        self.log(HUB, "20261203", f"20261203082000,LINK,{NET}", f"20261203083000,LINKDISC,{NET}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn(f"{HUB}: 2 sessions left alone: on or after its first record (2026-12-03), or today.", output)
        expected = [
            (MESA, OUTSIDER, "visitor", "IN", at("20261202080000"), at("20261202081000")),
            (MESA, OUTSIDER, "visitor", "IN", at("20261203080000"), at("20261203081000")),
            (HUB, OUTSIDER, "visitor", "IN", at("20261202080000"), at("20261202081000")),
            (HUB, OUTSIDER, "visitor", "IN", at("20261203090000"), at("20261203091000")),
        ]
        self.assertEqual(await self.sessions(), expected)
        before = await self.served()
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertEqual(await self.served(), before)
        self.assertEqual(before["totals"]["total"][MESA]["sessions_visitor"], 1)

    async def test_a_dry_run_reports_the_sessions_and_writes_nothing(self):
        self.log(HUB, "20261202", f"20261202080000,LINK,{OUTSIDER}", f"20261202081000,LINKDISC,{OUTSIDER}")
        code, output = self.run_import("--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn(f"{HUB}: 2026-12-02 to 2026-12-02 (1 day): 1 session (1 visitor)", output)
        self.assertFalse(self.data.exists() and any(self.data.iterdir()))

    async def test_the_map_renumbers_the_far_end_and_the_node(self):
        # Until 2026-12-02 Ridge Hill was 1980, and the hub was 1985.
        self.log("1985", "20261202", "20261202080000,LINK,1980", "20261202081000,LINKDISC,1980")
        code, output = self.run_import("--map", f"1980={RIDGE},..2026-12-02", "--map", f"1985={HUB},..2026-12-02")
        self.assertEqual(code, 0, output)
        self.assertEqual(await self.sessions(),
                         [(HUB, RIDGE, "club", "IN", at("20261202080000"), at("20261202081000"))])

    async def test_a_link_between_our_nodes_is_left_to_the_hubs_logs(self):
        # Only the repeater's logs were copied: the hub keeps this link, so it isn't imported.
        self.log(RIDGE, "20261202", f"20261202080000,LINKTRX,{HUB}", f"20261202081000,LINKDISC,{HUB}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertEqual(await self.sessions(), [])


class SessionsOffTests(HistoryImportCase):
    extra = ""

    async def test_with_connection_history_off_no_sessions_and_no_allowlists_are_read(self):
        self.log(HUB, "20261202", f"20261202080000,LINK,{OUTSIDER}", f"20261202081000,LINKDISC,{OUTSIDER}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn("Off ([sessions] enabled = no), so no sessions imported.", output)
        self.read_allowlists.assert_not_called()
        self.assertFalse((self.data / "sessions.db").exists())
        self.assertNotIn("sessions_visitor", (await self.served())["totals"]["total"][HUB])


def heard_rows(served):
    """Each served Last heard transmission as (node, source, heard_on, seconds, class), newest first."""
    return [(item["node"], item["source"], item["heard_on"], item["seconds"], item.get("class"))
            for item in served["heard"]["items"]]


class HeardImportTests(HistoryImportCase):
    async def test_own_and_link_key_ups_become_last_heard_with_their_links_class(self):
        self.allowlist = {MEMBER_NODE}
        self.log(RIDGE, "20261202",
                 f"20261202080000,LINKTRX,{HUB}",
                 "20261202090000,RXKEY,MAIN",
                 "20261202090010,RXUNKEY,MAIN",
                 f"20261202120000,LINKDISC,{HUB}")
        self.log(HUB, "20261202",
                 # A link up since before the logs begin: whether the hub dialed it is unknown.
                 f"20261202070000,RXKEY,{NET}",
                 f"20261202070004,RXUNKEY,{NET}",
                 # A partner's node is Partner whichever way it linked.
                 f"20261202073000,RXKEY,{PARTNER_HUB}",
                 f"20261202073002,RXUNKEY,{PARTNER_HUB}",
                 "20261202080000,LINK,1990",
                 "20261202090000,RXKEY,1990",
                 "20261202090010,RXUNKEY,1990",
                 f"20261202100000,LINKTRX,{NET}",
                 f"20261202100100,RXKEY,{NET}",
                 f"20261202100130,RXUNKEY,{NET}",
                 f"20261202103000,LINKDISC,{NET}",
                 f"20261202110000,LINK,{MEMBER_NODE}",
                 f"20261202110100,RXKEY,{MEMBER_NODE}",
                 f"20261202110105,RXUNKEY,{MEMBER_NODE}",
                 f"20261202110200,LINKDISC,{MEMBER_NODE}",
                 f"20261202111000,LINK(P),{APP}",
                 f"20261202111100,RXKEY,{APP}",
                 # Still keyed when the link ends: the key-up ends with it.
                 f"20261202111120,LINKDISC,{APP}",
                 "20261202120000,LINKDISC,1990")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertEqual(heard_rows(await self.served()), [
            (HUB, APP, [HUB], 20.0, "visitor"),
            (HUB, MEMBER_NODE, [HUB], 5.0, "member"),
            (HUB, NET, [HUB], 30.0, "linked"),
            (RIDGE, LOCAL, [RIDGE, HUB], 10.0, None),
            (HUB, PARTNER_HUB, [HUB], 2.0, "partner"),
            (HUB, NET, [HUB], 4.0, None),
        ])
        self.assertIn(f"{HUB}: 2026-12-02 to 2026-12-02 (1 day): 6 key-ups (6 from links)", output)
        self.assertIn(f"{RIDGE}: 2026-12-02 to 2026-12-02 (1 day): 1 key-up (1 from its own receiver)", output)

    async def test_only_days_before_the_nodes_first_last_heard_and_a_rerun_changes_nothing(self):
        history = HistoryStore(self.data / "history.db")
        history.add(Keyup(node=HUB, source=OUTSIDER, desc="", started=at("20261203120000"), ended=at("20261203120005")))
        history.close()
        for day in ("20261202", "20261203"):
            for node in (HUB, MESA):
                self.log(node, day, f"{day}090000,RXKEY,MAIN", f"{day}090003,RXUNKEY,MAIN")
        self.log(HUB, "20261203", "20261203100000,RXKEY,MAIN", "20261203100003,RXUNKEY,MAIN")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn(f"{HUB}: 2 key-ups left alone: on or after its first record (2026-12-03), or today.", output)
        served = await self.served()
        self.assertEqual(sorted((item["node"], item["started"]) for item in served["heard"]["items"]), sorted([
            (MESA, at("20261202090000")), (MESA, at("20261203090000")), (HUB, at("20261202090000")),
            (HUB, at("20261203120000")),
        ]))
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertEqual(await self.served(), served)

    async def test_a_key_up_on_a_link_whose_connect_isnt_logged_ends_at_its_disconnect(self):
        self.log(HUB, "20261202",
                 f"20261202070000,RXKEY,{NET}",
                 f"20261202070010,LINKDISC,{NET}",
                 f"20261202080000,LINK,{NET}",
                 f"20261202080100,RXKEY,{NET}",
                 f"20261202080105,RXUNKEY,{NET}",
                 f"20261202081000,LINKDISC,{NET}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertNotIn("repeated", output)
        self.assertEqual(heard_rows(await self.served()), [
            (HUB, NET, [HUB], 5.0, "visitor"),
            (HUB, NET, [HUB], 10.0, None),
        ])

    async def test_a_dry_run_reports_last_heard_and_writes_nothing(self):
        self.log(RIDGE, "20261202", "20261202090000,RXKEY,MAIN", "20261202090003,RXUNKEY,MAIN")
        code, output = self.run_import("--dry-run")
        self.assertEqual(code, 0, output)
        self.assertIn(f"{RIDGE}: 2026-12-02 to 2026-12-02 (1 day): 1 key-up (1 from its own receiver)", output)
        self.assertFalse(self.data.exists() and any(self.data.iterdir()))


class StockSiteHistoryTests(HistoryImportCase):
    nodes = STOCK_NODES

    async def test_without_roles_nothing_is_linked_and_last_heard_has_no_classes(self):
        self.log("1998", "20261202",
                 f"20261202090000,LINKTRX,{NET}",
                 f"20261202090100,RXKEY,{NET}",
                 f"20261202090105,RXUNKEY,{NET}",
                 f"20261202091000,LINKDISC,{NET}",
                 "20261202092000,LINK,1999",
                 "20261202093000,LINKDISC,1999")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        served = await self.served()
        self.assertEqual(await self.sessions(), [
            ("1998", NET, "visitor", "OUT", at("20261202090000"), at("20261202091000")),
            ("1998", "1999", "club", "IN", at("20261202092000"), at("20261202093000")),
        ])
        self.assertEqual(heard_rows(served), [("1998", NET, ["1998"], 5.0, None)])


class KeepDaysTests(HistoryImportCase):
    keep_days = 3

    async def test_what_the_service_would_remove_at_once_is_left_out(self):
        today = datetime.now(ZoneInfo("America/Denver"))
        for back in (5, 1):
            stamp = datetime.fromtimestamp(today.timestamp() - back * 86400, today.tzinfo).strftime("%Y%m%d")
            self.log(HUB, stamp, f"{stamp}090000,LINK,{OUTSIDER}", f"{stamp}090100,RXKEY,{OUTSIDER}",
                     f"{stamp}090105,RXUNKEY,{OUTSIDER}", f"{stamp}091000,LINKDISC,{OUTSIDER}")
        code, output = self.run_import()
        self.assertEqual(code, 0, output)
        self.assertIn("1 session older than [sessions] keep_days (3), which the service would remove at once,"
                      " left out.", output)
        self.assertIn("1 key-up older than [history] keep_days (3), which the service would remove at once,"
                      " left out.", output)
        served = await self.served()
        self.assertEqual(len(served["sessions"]["items"]), 1)
        self.assertEqual(len(served["heard"]["items"]), 1)


class AllowlistAmi:
    """A loopback Asterisk manager that answers ``database show allowlist/<node>`` from ``lists``, or refuses."""

    def __init__(self, lists, refuse=False):
        self.lists = lists
        self.refuse = refuse
        self.commands = []

    async def start(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _serve(self, reader, writer):
        writer.write(b"Asterisk Call Manager/7.0.3\r\n")
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"Response: Success\r\nMessage: Authentication accepted\r\n\r\n")
            while raw := await reader.readuntil(b"\r\n\r\n"):
                headers = dict(line.split(": ", 1) for line in raw.decode().split("\r\n") if ": " in line)
                if headers.get("ACTION") != "Command":
                    continue
                self.commands.append(headers["Command"])
                node = headers["Command"].rsplit("/", 1)[1]
                if self.refuse:
                    reply = "Response: Error\r\nMessage: Permission denied\r\n"
                else:
                    lines = [f"Output: /allowlist/{node}/{entry}    : added" for entry in self.lists.get(node, ())]
                    reply = "Response: Success\r\nMessage: Command output follows\r\n" + "".join(
                        f"{line}\r\n" for line in [*lines, f"Output: {len(lines)} results found."])
                writer.write(f"{reply}ActionID: {headers['ActionID']}\r\n\r\n".encode())
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def close(self):
        self.server.close()
        await self.server.wait_closed()


class AllowlistTests(HistoryImportCase):
    """Today's allowlists, read over AMI from the hub (never the partner's), the way the live dashboard reads them."""

    async def start_ami(self, **options):
        ami = AllowlistAmi({HUB: (MEMBER_NODE, APP.lower())}, **options)
        await ami.start()
        self.addAsyncCleanup(ami.close)
        (Path(self.tmp.name) / "nodes.ini").write_text(
            HISTORY_NODES.replace("hub.demo.invalid", f"127.0.0.1\nport = {ami.port}"), encoding="utf-8")
        self.allowlists_patch.stop()
        self.log(HUB, "20261202",
                 f"20261202090000,LINK,{MEMBER_NODE}", f"20261202091000,LINKDISC,{MEMBER_NODE}",
                 f"20261202092000,LINK,{APP}", f"20261202093000,LINKDISC,{APP}",
                 f"20261202094000,LINK,{OUTSIDER}", f"20261202095000,LINKDISC,{OUTSIDER}")
        return ami

    async def test_members_come_from_todays_allowlists(self):
        ami = await self.start_ami()
        # The import runs its own event loop, as it does from the command line.
        code, output = await asyncio.to_thread(self.run_import)
        self.assertEqual(code, 0, output)
        self.assertEqual(ami.commands, [f"database show allowlist/{HUB}"])
        self.assertIn(f"Members: by today's allowlists of {HUB} (2 entries), not those of the days imported.", output)
        classes = {remote: cls for _node, remote, cls, *_ in await self.sessions()}
        self.assertEqual(classes, {MEMBER_NODE: "member", APP: "member", OUTSIDER: "visitor"})

    async def test_an_allowlist_that_cant_be_read_makes_no_members(self):
        await self.start_ami(refuse=True)
        code, output = await asyncio.to_thread(self.run_import)
        self.assertEqual(code, 0, output)
        self.assertIn(f"Could not read the allowlist of {HUB} (refused): nobody on it is a Member.", output)
        classes = {remote: cls for _node, remote, cls, *_ in await self.sessions()}
        self.assertEqual(classes, {MEMBER_NODE: "visitor", APP: "visitor", OUTSIDER: "visitor"})
