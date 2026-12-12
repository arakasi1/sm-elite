"""import-archive (fork feature): app_rpt's activity logs into the daily totals, checked through the HTTP app."""

import contextlib
import io
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from smelite.__main__ import main
from smelite.archive import HISTORY_DB, TOTALS_DB, hold_for_service
from smelite.auth import AuthStore
from smelite.config import load_settings
from smelite.history import HistoryStore
from smelite.monitor import Engine
from smelite.server import forwarded, guard, headers
from smelite.server import totals as totals_api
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

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.archive = root / "archive"
        self.data = root / "data"
        self.config = root / "smelite.ini"
        self.config.write_text(
            "[server]\ndata_dir = data\n\n[nodes]\nfile = nodes.ini\n\n[history]\ntimezone = America/Denver\n",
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
        try:
            cookie = {}
            if role is not None:
                auth.create_user(role, "long-password", role)
                cookie = {"Cookie": f"smelite={auth.create_session(auth.get_user(role))}"}
            app = web.Application(middlewares=[forwarded, headers, guard])
            app["engine"] = Engine(settings, auth=auth, directory=None, history=history, totals=totals)
            app.router.add_get("/api/totals", totals_api)
            async with TestClient(TestServer(app)) as client:
                response = await client.get(path, headers=cookie)
                return response.status, await response.json()
        finally:
            history.close()
            totals.close()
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
