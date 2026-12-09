"""Slow websocket clients, poll and stats failures, voter routing, and directory refresh."""

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aiohttp import ClientConnectionError, ClientPayloadError, ClientSession, ServerDisconnectedError, web
from aiohttp.test_utils import TestServer

from smelite import monitor
from smelite.astdb import NodeDirectory
from smelite.config import NodeConfig, Settings
from smelite.monitor import Engine, Hub
from smelite.stats import StatsCache


class FakeSocket:
    def __init__(self, stall=False):
        self.stall = stall
        self.sent = []

    async def send_json(self, payload):
        if self.stall:
            await asyncio.sleep(60)
        self.sent.append(payload)


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def test_stalled_client_is_aborted_and_others_still_get_updates(self):
        hub = Hub()
        slow, fast = FakeSocket(stall=True), FakeSocket()
        transport = mock.Mock()
        hub.add(slow, transport)
        hub.add(fast)
        hub.subscribe(slow, {"1998"})
        hub.subscribe(fast, {"1998"})
        with mock.patch.object(monitor, "SEND_TIMEOUT", 0.05):
            await asyncio.wait_for(hub.publish({"type": "snapshot", "data": {}}, only="1998"), 1)
        transport.abort.assert_called_once()
        self.assertEqual(len(fast.sent), 1)
        self.assertNotIn(slow, hub.clients)
        self.assertNotIn(slow, hub.transports)

    async def test_voter_with_its_own_id_reaches_the_watching_node(self):
        hub = Hub()
        socket = FakeSocket()
        hub.add(socket)
        hub.subscribe(socket, {"2000"})
        await hub.publish_voter("2000", "2001", {"node": "2001", "voted": None, "clients": []})
        self.assertEqual([(item["type"], item["node"]) for item in socket.sent], [("voter", "2001")])

        late = FakeSocket()
        hub.add(late)
        hub.subscribe(late, {"2000"})
        await hub.replay(late)
        self.assertEqual([(item["type"], item["node"]) for item in late.sent], [("voter", "2001")])

    async def test_poll_group_publishes_voters_under_the_node(self):
        node = NodeConfig(node="2000", host="demo", port=0, user="demo", password="", voters=["2001"])
        engine = Engine(Settings(demo=True, nodes=[node]), auth=None, directory=None)
        socket = FakeSocket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, {"2000"})
        await engine._poll_group(["2000"], {"2000"})
        voters = [item for item in socket.sent if item["type"] == "voter"]
        self.assertEqual([item["node"] for item in voters], ["2001"])


class EngineFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_write_error_does_not_stop_the_poll(self):
        history = mock.Mock()
        history.add.side_effect = sqlite3.OperationalError("disk I/O error")
        engine = Engine(Settings(demo=True), auth=None, directory=None, history=history)
        heard = []

        async def publish_heard(node, done, live):
            heard.append((node, done, live))

        engine.hub.publish_heard = publish_heard
        snap = {"node": "1998", "online": True, "rx_keyed": True, "conns": []}
        await engine._record(dict(snap, rx_keyed=True))
        engine.keys.open[("1998", "local")].started -= 5
        with self.assertLogs("smelite", "WARNING"):
            await engine._record(dict(snap, rx_keyed=False))
        self.assertEqual(heard[-1], ("1998", [], []))

        history.prune.side_effect = sqlite3.OperationalError("disk I/O error")
        with self.assertLogs("smelite", "WARNING"):
            engine._prune()

    async def test_unexpected_task_end_is_logged(self):
        engine = Engine(Settings(demo=True), auth=None, directory=None)

        async def broken():
            raise RuntimeError("boom")

        task = asyncio.create_task(broken(), name="poll")
        await asyncio.gather(task, return_exceptions=True)
        with self.assertLogs("smelite", "ERROR") as logged:
            engine._task_done(task)
        self.assertIn("poll", logged.output[0])

    async def test_malformed_stats_payload_is_recorded_as_an_error(self):
        for payload in ([], {"stats": "x"}, {"stats": {"data": {"totaltxtime": "12.5"}}}, {"stats": {"data": {"links": {"a": 1}}}}):
            response = mock.MagicMock(status=200)
            response.json = mock.AsyncMock(return_value=payload)
            context = mock.MagicMock()
            context.__aenter__ = mock.AsyncMock(return_value=response)
            context.__aexit__ = mock.AsyncMock(return_value=False)
            engine = SimpleNamespace(
                settings=SimpleNamespace(demo=False),
                http=SimpleNamespace(get=lambda url: context),
                stats=StatsCache(),
            )
            activity = await Engine._fetch_stats(engine, "2000")
            self.assertEqual(activity.error, "stats unparseable", payload)


class DirectoryRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def refresh(self, body: bytes, existing: str):
        async def handler(request):
            return web.Response(body=body, content_type="text/plain", charset="utf-8")

        app = web.Application()
        app.router.add_get("/astdb.txt", handler)
        async with TestServer(app) as server, ClientSession() as session:
            with tempfile.TemporaryDirectory() as tmp:
                public = Path(tmp) / "astdb.txt"
                public.write_text(existing)
                directory = NodeDirectory(public, Path(tmp) / "private.txt", str(server.make_url("/astdb.txt")), 15)
                await directory.refresh(session)
                return directory.rows, public.read_text()

    async def test_empty_download_keeps_the_directory(self):
        with self.assertLogs("smelite", "WARNING"):
            rows, text = await self.refresh(b"", "2000|N0CALL|Hub|Here\n")
        self.assertIn("2000", rows)
        self.assertEqual(text, "2000|N0CALL|Hub|Here\n")

    async def test_non_utf8_download_is_read(self):
        rows, _text = await self.refresh("2001|N0CALL|Caf\xe9|Here\n".encode("latin-1"), "")
        self.assertEqual(rows["2001"]["call"], "N0CALL")

    def make(self, tmp, session_get=None):
        public = Path(tmp) / "astdb.txt"
        private = Path(tmp) / "private.txt"
        public.write_text("2000|N0CALL|Hub|Here\n")
        private.write_text("3000|W0PRV|Mine|Here\n")
        return NodeDirectory(public, private, "http://example.invalid/astdb.txt", 15), public

    async def test_download_errors_still_reload_files_and_stamp_loaded_at(self):
        errors = (
            ClientConnectionError("x"),
            ServerDisconnectedError(),
            ClientPayloadError("x"),
            asyncio.TimeoutError(),
        )
        for error in errors:
            with tempfile.TemporaryDirectory() as tmp:
                directory, _public = self.make(tmp)
                session = SimpleNamespace(get=mock.Mock(side_effect=error))
                await directory.refresh(session)
                self.assertFalse(directory.needs_refresh(), error)
                self.assertIn("3000", directory.rows, error)
                self.assertIn("2000", directory.rows, error)

    async def test_error_while_reading_body_is_survived(self):
        response = mock.MagicMock(status=200)
        response.text = mock.AsyncMock(side_effect=ClientPayloadError("cut"))
        context = mock.MagicMock()
        context.__aenter__ = mock.AsyncMock(return_value=response)
        context.__aexit__ = mock.AsyncMock(return_value=False)
        with tempfile.TemporaryDirectory() as tmp:
            directory, _public = self.make(tmp)
            await directory.refresh(SimpleNamespace(get=lambda url, timeout: context))
            self.assertFalse(directory.needs_refresh())
            self.assertIn("3000", directory.rows)

    async def test_write_failure_still_reloads_files_and_stamps_loaded_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory, public = self.make(tmp)
            response = mock.MagicMock(status=200)
            response.text = mock.AsyncMock(return_value="2001|N0CALL|New|Here\n")
            context = mock.MagicMock()
            context.__aenter__ = mock.AsyncMock(return_value=response)
            context.__aexit__ = mock.AsyncMock(return_value=False)
            with mock.patch("smelite.astdb.os.replace", side_effect=OSError("disk full")):
                await directory.refresh(SimpleNamespace(get=lambda url, timeout: context))
            self.assertFalse(directory.needs_refresh())
            self.assertIn("3000", directory.rows)
            self.assertEqual(public.read_text(), "2000|N0CALL|Hub|Here\n")

    async def test_html_body_with_200_leaves_file_and_rows_unchanged(self):
        with self.assertLogs("smelite", "WARNING"):
            rows, text = await self.refresh(b"<html><body>Bad Gateway</body></html>", "2000|N0CALL|Hub|Here\n")
        self.assertEqual(text, "2000|N0CALL|Hub|Here\n")
        self.assertEqual(list(rows), ["2000"])

    async def test_rejected_body_stamps_loaded_at_and_keeps_private_overlay(self):
        async def handler(request):
            return web.Response(body=b"<html>oops</html>", content_type="text/html")

        app = web.Application()
        app.router.add_get("/astdb.txt", handler)
        async with TestServer(app) as server, ClientSession() as session:
            with tempfile.TemporaryDirectory() as tmp:
                directory, _public = self.make(tmp)
                directory.url = str(server.make_url("/astdb.txt"))
                with self.assertLogs("smelite", "WARNING"):
                    await directory.refresh(session)
                self.assertFalse(directory.needs_refresh())
                self.assertIn("3000", directory.rows)
                self.assertIn("2000", directory.rows)

    async def test_html_error_body_keeps_the_directory(self):
        with self.assertLogs("smelite", "WARNING"):
            rows, text = await self.refresh(b"<html>error</html>\n", "2000|N0CALL|Hub|Here\n")
        self.assertIn("2000", rows)
        self.assertEqual(text, "2000|N0CALL|Hub|Here\n")

    async def test_html_nav_lines_do_not_replace_the_directory(self):
        with self.assertLogs("smelite", "WARNING"):
            rows, text = await self.refresh(
                b"Home | Status | Help | Contact\n",
                "2000|N0CALL|Hub|Here\n",
            )
        self.assertIn("2000", rows)
        self.assertEqual(text, "2000|N0CALL|Hub|Here\n")

    async def test_missing_public_file_keeps_loaded_rows(self):
        import aiohttp

        with tempfile.TemporaryDirectory() as tmp:
            public = Path(tmp) / "astdb.txt"
            private = Path(tmp) / "private.txt"
            public.write_text("2000|N0CALL|Hub|Here\n")
            private.write_text("1999|N0PRIV|Private|Here\n")
            directory = NodeDirectory(public, private, "http://127.0.0.1:9/astdb.txt", 15)
            directory.load_files()
            public.unlink()
            session = mock.AsyncMock()
            session.get = mock.Mock(side_effect=aiohttp.ClientConnectionError("down"))
            with self.assertLogs("smelite", "WARNING"):
                await directory.refresh(session)
            self.assertEqual(set(directory.rows), {"2000", "1999"})

    async def test_client_error_backs_off_and_keeps_the_overlay(self):
        import aiohttp
        import time

        with tempfile.TemporaryDirectory() as tmp:
            public = Path(tmp) / "astdb.txt"
            private = Path(tmp) / "private.txt"
            public.write_text("2000|N0CALL|Hub|Here\n")
            private.write_text("1999|N0PRIV|Private|Here\n")
            directory = NodeDirectory(public, private, "http://127.0.0.1:9/astdb.txt", 15)
            directory.load_files()
            stale = time.time() - directory.refresh_seconds - 1
            directory.loaded_at = stale
            self.assertTrue(directory.needs_refresh(time.time()))
            session = mock.AsyncMock()
            session.get = mock.Mock(side_effect=aiohttp.ClientConnectionError("down"))
            with self.assertLogs("smelite", "WARNING"):
                await directory.refresh(session)
            self.assertGreater(directory.loaded_at, stale)
            self.assertFalse(directory.needs_refresh(directory.loaded_at + 60))
            self.assertEqual(set(directory.rows), {"2000", "1999"})
            self.assertEqual(public.read_text(), "2000|N0CALL|Hub|Here\n")


class ScheduleLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_schedule_loop_survives_a_listing_failure(self):
        from datetime import datetime

        engine = Engine(Settings(demo=True), auth=None, directory=None)
        engine.schedule = SimpleNamespace(jobs=mock.Mock(return_value=[]))
        engine.stop = asyncio.Event()
        seen_last = []
        moment = datetime(2024, 1, 1, 12, 0)
        runs = {"n": 0}

        async def run_due(_moment):
            runs["n"] += 1
            if runs["n"] == 1:
                raise RuntimeError("locked")

        engine.run_due = run_due

        def due_minutes(last, now):
            seen_last.append(last)
            if len(seen_last) >= 2:
                engine.stop.set()
            return [moment]

        with mock.patch.object(monitor, "due_minutes", side_effect=due_minutes), \
                mock.patch.object(monitor.asyncio, "sleep", mock.AsyncMock()):
            with self.assertLogs("smelite", "ERROR"):
                await engine._schedule_loop()
        self.assertEqual(runs["n"], 2)
        # A failed pass must not advance last, or that due minute is skipped.
        self.assertEqual(seen_last[0], seen_last[1])

    async def test_schedule_advances_last_after_each_successful_minute(self):
        from datetime import datetime

        engine = Engine(Settings(demo=True), auth=None, directory=None)
        moments = [datetime(2024, 1, 1, 12, 0), datetime(2024, 1, 1, 12, 1)]
        calls = []

        async def run_due(moment):
            calls.append(moment)
            if moment == moments[1]:
                raise RuntimeError("listing failed")

        engine.schedule = SimpleNamespace(jobs=mock.Mock(return_value=[]))
        engine.run_due = run_due
        engine.stop = asyncio.Event()
        seen_last = []

        def due(last, now):
            seen_last.append(last)
            if len(seen_last) == 1:
                return list(moments)
            engine.stop.set()
            return []

        with mock.patch.object(monitor, "due_minutes", side_effect=due), \
                mock.patch.object(monitor.asyncio, "sleep", mock.AsyncMock()):
            with self.assertLogs("smelite", "ERROR"):
                await engine._schedule_loop()
        self.assertEqual(calls, moments)
        # First minute succeeded; last advanced past it before the second failed.
        self.assertGreaterEqual(seen_last[1], moments[0].timestamp())
        self.assertLess(seen_last[1], moments[1].timestamp())


if __name__ == "__main__":
    unittest.main()
