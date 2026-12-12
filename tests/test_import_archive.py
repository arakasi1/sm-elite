"""import-archive (fork feature): app_rpt's activity logs into the daily totals, and renaming a node's history,
checked through the HTTP app."""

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

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.archive = root / "archive"
        self.data = root / "data"
        self.config = root / "smelite.ini"
        self.config.write_text(
            "[server]\ndata_dir = data\n\n[nodes]\nfile = nodes.ini\n\n[history]\ntimezone = America/Denver\n"
            + self.extra,
            encoding="utf-8",
        )
        (root / "nodes.ini").write_text(self.nodes, encoding="utf-8")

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

    NODE_COLUMNS = {"node", "source", "remote", "target"}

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

