"""Node status input checks, password checks off the event loop, AMI back-off, and web hardening."""

import asyncio
import importlib.util
import os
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

from smelite import ami
from smelite.admin import tail_lines
from smelite.auth import AuthStore, User
from smelite.monitor import Hub
from smelite.server import SECURITY_HEADERS, _recent_failures, command, guard, headers, health, websocket

STATUS_SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "ast_node_status_update.py"


def load_status_script():
    # Prefer the real package; otherwise a minimal stub is enough for import-time checks.
    try:
        import requests  # noqa: F401
    except ImportError:
        stub = types.ModuleType("requests")
        request_exc = type("RequestException", (Exception,), {})
        stub.exceptions = types.SimpleNamespace(
            RequestException=request_exc,
            ConnectionError=type("ConnectionError", (request_exc,), {}),
            Timeout=type("Timeout", (request_exc,), {}),
        )
        stub.Session = mock.Mock
        stub.get = mock.Mock
        with mock.patch.dict(sys.modules, {"requests": stub}):
            spec = importlib.util.spec_from_file_location("smelite_node_status", STATUS_SCRIPT)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        return module
    spec = importlib.util.spec_from_file_location("smelite_node_status", STATUS_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

class PlayPathTests(unittest.TestCase):
    def test_runtime_tts_path_passes_check_command(self):
        from smelite.commands import check_command

        path = "/run/smelite/tts-abc123"
        self.assertEqual(
            check_command(f"rpt localplay 1998 {path}"),
            f"rpt localplay 1998 {path}",
        )
        self.assertEqual(
            check_command(f"rpt playback 1998 {path}"),
            f"rpt playback 1998 {path}",
        )


class NodeStatusInputTests(unittest.TestCase):
    def setUp(self):
        self.script = load_status_script()

    def test_only_plain_node_numbers_are_kept(self):
        values = ["1998", "$(touch${IFS}/tmp/x)", "", "2000", "1998", "`id`", "12a"]
        with mock.patch("builtins.print"):
            self.assertEqual(self.script.clean_nodes(values), ["1998", "2000"])

    def test_alert_quotes_and_backslashes_are_escaped(self):
        self.assertEqual(
            self.script.alert_command("1998", 'Flood "Warning" a\\b\n'),
            'rpt set variable 1998 ALERT="Flood \\"Warning\\" a\\\\b"',
        )

    def test_alert_is_set_without_a_shell(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(self.script.subprocess, "run", side_effect=run), mock.patch("builtins.print"):
            status = self.script.update_node_variables("1998", "Up 1 day", "0.1", "40C", "Sunny", "10%", "$(reboot)")
        self.assertEqual(status, "ok")
        for argv, kwargs in calls:
            self.assertIsInstance(argv, list)
            self.assertNotIn("bash", argv)
            self.assertFalse(kwargs.get("shell"))
        self.assertEqual(calls[-1][0], ["/usr/sbin/asterisk", "-rx", 'rpt set variable 1998 ALERT="$(reboot)"'])

    def test_bad_node_is_refused_before_anything_runs(self):
        with mock.patch.object(self.script.subprocess, "run") as run, mock.patch("builtins.print"):
            status = self.script.update_node_variables("$(id)", "", "", "", "", "", "")
        self.assertEqual(status, "skip_rpt")
        run.assert_not_called()


class NodeStatusAlertTests(unittest.TestCase):
    """What one updater run writes to each node's ALERT for a SkywarnPlus-NG answer."""

    def run_updater(self, master_enable="yes", payload=None):
        """Run the script as the timer does and return each node's ALERT command."""
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        ini = Path(work.name) / "node_info.ini"
        ini.write_text(
            "[general]\nNODE = 1998 1999\nWX_CODE = 00000\nWX_LOCATION =\nTEMP_UNIT = F\n"
            f"[skywarnplus]\nMASTER_ENABLE = {master_enable}\nAPI_URL = http://127.0.0.1:8100\n",
            encoding="utf-8",
        )
        response = SimpleNamespace(status_code=200, url="http://127.0.0.1:8100/api/status", text="", json=lambda: payload)
        session = mock.Mock()
        session.get.return_value = response
        request_exc = type("RequestException", (Exception,), {})
        fake_requests = types.ModuleType("requests")
        fake_requests.exceptions = types.SimpleNamespace(
            RequestException=request_exc,
            ConnectionError=type("ConnectionError", (request_exc,), {}),
            Timeout=type("Timeout", (request_exc,), {}),
        )
        fake_requests.Session = mock.Mock(return_value=session)
        commands = []

        def run(argv, **kwargs):
            commands.append(argv)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        real_isfile = os.path.isfile
        with mock.patch.dict(sys.modules, {"requests": fake_requests}), \
                mock.patch.dict(os.environ, {"SMELITE_NODE_INFO": str(ini)}), \
                mock.patch("subprocess.run", side_effect=run), \
                mock.patch("os.path.isfile", side_effect=lambda p: p == "/etc/asterisk/rpt.conf" or real_isfile(p)), \
                mock.patch("builtins.print"), \
                self.assertRaises(SystemExit):
            import runpy
            runpy.run_path(str(STATUS_SCRIPT), run_name="__main__")
        alerts = {}
        for argv in commands:
            if len(argv) == 3 and argv[0] == "/usr/sbin/asterisk" and " ALERT=" in argv[2]:
                alerts[argv[2].split()[3]] = argv[2].split(" ALERT=", 1)[1]
        return alerts

    def test_disabled_publishes_an_empty_alert(self):
        self.assertEqual(self.run_updater(master_enable="no"), {"1998": '""', "1999": '""'})

    def test_no_alerts_publishes_an_empty_alert(self):
        alerts = self.run_updater(payload={"has_alerts": False, "alerts": []})
        self.assertEqual(alerts, {"1998": '""', "1999": '""'})

    def test_real_alert_still_publishes_its_text(self):
        alerts = self.run_updater(payload={
            "has_alerts": True,
            "alerts": [],
            "alerts_by_node": {
                "1998": {"has_alerts": True, "alerts": [{"event": "Tornado Warning", "severity": "Extreme"}]},
                "1999": {"has_alerts": False, "alerts": []},
            },
        })
        self.assertIn("Tornado Warning", alerts["1998"])
        # A quiet node must not borrow the first node's alert.
        self.assertEqual(alerts["1999"], '""')


class NodeStatusUnitTests(unittest.TestCase):
    UNIT = STATUS_SCRIPT.parent.parent / "debian" / "sm-elite.sm-elite-node-status.service"
    DASHBOARD = STATUS_SCRIPT.parent.parent / "debian" / "sm-elite.service"
    POSTINST = STATUS_SCRIPT.parent.parent / "debian" / "sm-elite.postinst"

    def test_updater_runs_as_asterisk_not_root(self):
        import configparser

        unit = configparser.ConfigParser(strict=False, interpolation=None)
        unit.optionxform = str
        unit.read(self.UNIT)
        service = unit["Service"]
        self.assertEqual(service["User"], "asterisk")
        self.assertEqual(service["Group"], "asterisk")
        self.assertEqual(service["NoNewPrivileges"], "yes")

    def test_dashboard_keeps_sudo_but_sandboxes_the_rest(self):
        import configparser

        unit = configparser.ConfigParser(strict=False, interpolation=None)
        unit.optionxform = str
        unit.read(self.DASHBOARD)
        service = unit["Service"]
        self.assertEqual(service["NoNewPrivileges"], "no")
        self.assertEqual(service["ProtectSystem"], "full")
        self.assertEqual(service["RuntimeDirectory"], "smelite")
        self.assertEqual(service["RuntimeDirectoryMode"], "0755")
        self.assertEqual(service["UMask"], "0077")
        paths = service["ReadWritePaths"]
        self.assertIn("/etc/sm-elite", paths)
        self.assertIn("/var/lib/sm-elite", paths)
        for optional in ("/etc/asterisk", "/var/backups/smelite", "/usr/local/share/asterisk/sounds"):
            self.assertIn(f"-{optional}", paths)

    def test_postinst_creates_helper_write_dirs_for_readwritepaths(self):
        text = self.POSTINST.read_text(encoding="utf-8")
        self.assertIn("install -d -m 0700 /var/backups/smelite", text)
        self.assertIn("if [ ! -e /usr/local/share/asterisk/sounds ]", text)
        self.assertIn('install -d -m 2755 -o asterisk -g "$(id -gn asterisk)"', text)
        self.assertIn("install -d -m 0755 /usr/local/share/asterisk/sounds", text)


class SkywarnUrlTests(unittest.TestCase):
    def setUp(self):
        self.script = load_status_script()

    def test_safe_local_urls_are_kept(self):
        self.assertEqual(self.script.skywarn_api_base("http://127.0.0.1:8100/"), "http://127.0.0.1:8100")
        urls, headers = self.script.skywarn_api_target("http://localhost:8100")
        self.assertEqual(urls, ["http://127.0.0.1:8100", "http://[::1]:8100"])
        self.assertEqual(headers.get("Host"), "localhost:8100")
        urls, headers = self.script.skywarn_api_target("https://localhost/")
        self.assertEqual(urls, ["https://127.0.0.1", "https://[::1]"])
        self.assertEqual(headers.get("Host"), "localhost")
        infos = [(self.script.socket.AF_INET, self.script.socket.SOCK_STREAM, 0, "", ("203.0.113.10", 0))]
        with mock.patch.object(self.script.socket, "getaddrinfo", return_value=infos):
            self.assertEqual(
                self.script.skywarn_api_base("https://skywarn.example/skywarnplus-ng"),
                "https://203.0.113.10/skywarnplus-ng",
            )
            urls, headers = self.script.skywarn_api_target("https://skywarn.example/skywarnplus-ng")
            self.assertEqual(urls, ["https://203.0.113.10/skywarnplus-ng"])
            self.assertEqual(headers.get("Host"), "skywarn.example")

    def test_skywarn_get_keeps_path_parameters_on_the_base(self):
        requests_mod = self.script.requests
        ok = SimpleNamespace(status_code=200, text="{}")
        session = mock.Mock()
        session.get.return_value = ok
        session.mount = mock.Mock()
        session.close = mock.Mock()
        with mock.patch.object(requests_mod, "Session", return_value=session):
            self.script.skywarn_get("http://10.0.0.5:8100/skywarn;tenant=radio", {}, "/api/status")
        self.assertEqual(session.get.call_args.args[0], "http://10.0.0.5:8100/skywarn;tenant=radio/api/status")

    def test_hostname_keeps_all_safe_addresses_for_fallback(self):
        infos = [
            (self.script.socket.AF_INET, self.script.socket.SOCK_STREAM, 0, "", ("10.0.0.5", 0)),
            (self.script.socket.AF_INET, self.script.socket.SOCK_STREAM, 0, "", ("10.0.0.6", 0)),
            (self.script.socket.AF_INET6, self.script.socket.SOCK_STREAM, 0, "", ("2001:db8::1", 0, 0, 0)),
        ]
        with mock.patch.object(self.script.socket, "getaddrinfo", return_value=infos):
            urls, headers = self.script.skywarn_api_target("http://skywarn.example:8100")
        self.assertEqual(
            urls,
            ["http://10.0.0.5:8100", "http://10.0.0.6:8100", "http://[2001:db8::1]:8100"],
        )
        self.assertEqual(headers.get("Host"), "skywarn.example:8100")

    def test_skywarn_get_falls_back_across_pinned_addresses(self):
        requests_mod = self.script.requests
        ok = SimpleNamespace(status_code=200, text="{}")
        session = mock.Mock()
        session.get.side_effect = [
            requests_mod.exceptions.ConnectionError("down"),
            ok,
        ]
        session.mount = mock.Mock()
        session.close = mock.Mock()
        with mock.patch.object(requests_mod, "Session", return_value=session):
            response = self.script.skywarn_get(
                ["http://10.0.0.5:8100", "http://10.0.0.6:8100"],
                {"Host": "skywarn.example:8100"},
                "/api/status",
            )
        self.assertIs(response, ok)
        self.assertEqual(
            [call.kwargs.get("proxies") for call in session.get.call_args_list],
            [{"http": None, "https": None}, {"http": None, "https": None}],
        )
        self.assertEqual(
            [call.args[0] for call in session.get.call_args_list],
            ["http://10.0.0.5:8100/api/status", "http://10.0.0.6:8100/api/status"],
        )

    def test_skywarn_get_honors_ca_bundle_without_trust_env(self):
        requests_mod = self.script.requests
        ok = SimpleNamespace(status_code=200, text="{}")
        session = mock.Mock()
        session.get.return_value = ok
        session.mount = mock.Mock()
        session.close = mock.Mock()
        with tempfile.NamedTemporaryFile() as ca:
            with mock.patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": ca.name}, clear=False):
                with mock.patch.object(requests_mod, "Session", return_value=session):
                    with mock.patch.object(self.script, "_host_ssl_adapter", return_value=object()):
                        self.script.skywarn_get(
                            "https://203.0.113.10",
                            {"Host": "skywarn.example"},
                            "/api/status",
                        )
        self.assertFalse(session.trust_env)
        self.assertEqual(session.get.call_args.kwargs["verify"], ca.name)
        self.assertEqual(session.get.call_args.kwargs["proxies"], {"http": None, "https": None})
        session.mount.assert_called_once()

    def test_unsafe_urls_are_refused(self):
        for bad in (
            "file:///etc/passwd",
            "gopher://127.0.0.1:70/",
            "http://169.254.169.254/latest/meta-data",
            "http://[fd00:ec2::254]/",
            "http://[::ffff:169.254.169.254]/",
            "http://100.100.100.200/",
            "http://metadata.google.internal/",
            "http://user:pass@127.0.0.1:8100/",
            "http://127.0.0.1:bad/",
            "http://bad..example:8100/",
            "",
            "not a url",
        ):
            self.assertIsNone(self.script.skywarn_api_base(bad), bad)

    def test_hostname_resolving_to_link_local_is_refused(self):
        infos = [(self.script.socket.AF_INET, self.script.socket.SOCK_STREAM, 0, "", ("169.254.169.254", 0))]
        with mock.patch.object(self.script.socket, "getaddrinfo", return_value=infos):
            self.assertIsNone(self.script.skywarn_api_base("http://evil.example/api"))

    def test_hostname_resolving_to_aws_imds_v6_is_refused(self):
        infos = [(self.script.socket.AF_INET6, self.script.socket.SOCK_STREAM, 0, "", ("fd00:ec2::254", 0, 0, 0))]
        with mock.patch.object(self.script.socket, "getaddrinfo", return_value=infos):
            self.assertIsNone(self.script.skywarn_api_base("http://evil.example/api"))

    def test_uptime_and_disk_use_argv_not_a_shell(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if argv[:1] == ["uptime"]:
                return SimpleNamespace(returncode=0, stdout=" 10:00:00 up 1 day,  load average: 0.1, 0.2, 0.3\n", stderr="")
            if argv[:1] == ["df"]:
                return SimpleNamespace(returncode=0, stdout="Filesystem Size Used Avail Use% Mounted\n/dev/sda1 10G 4G 6G 40% /\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(self.script.subprocess, "run", side_effect=run):
            self.assertIsNotNone(self.script.get_uptime())
            self.assertIsNotNone(self.script.get_cpu_load())
            self.assertIn("40%", self.script.get_disk_usage())
        for argv, kwargs in calls:
            self.assertIsInstance(argv, list)
            self.assertFalse(kwargs.get("shell"))


class AuthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "smelite.db"
        self.auth = AuthStore(self.db_path)
        self.auth.create_user("admin", "correct horse", "admin")

    def tearDown(self):
        self.auth.close()
        self.tmp.cleanup()

    def test_database_file_is_owner_only(self):
        self.assertEqual(self.db_path.stat().st_mode & 0o777, 0o600)

    async def test_verify_async_matches_verify(self):
        self.assertEqual((await self.auth.verify_async("admin", "correct horse")).name, "admin")
        self.assertIsNone(await self.auth.verify_async("admin", "wrong password"))
        self.assertIsNone(await self.auth.verify_async("nobody", "correct horse"))

    async def test_hashing_runs_off_the_event_loop(self):
        with mock.patch("smelite.auth.asyncio.to_thread", wraps=asyncio.to_thread) as to_thread:
            await self.auth.verify_async("admin", "correct horse")
        to_thread.assert_called_once()

    def test_unknown_names_still_check_a_hash(self):
        with mock.patch("smelite.auth._verify_password", return_value=False) as check:
            self.assertIsNone(self.auth.verify("nobody", "x"))
        check.assert_called_once()

    def test_expired_sessions_are_pruned(self):
        user = self.auth.get_user("admin")
        old = self.auth.create_session(user)
        self.auth._db.execute("UPDATE sessions SET expires = 0 WHERE token = ?", (old,))
        self.auth._db.commit()
        fresh = self.auth.create_session(user)
        tokens = [row[0] for row in self.auth._db.execute("SELECT token FROM sessions")]
        self.assertEqual(tokens, [fresh])


class AmiBackoffTests(unittest.IsolatedAsyncioTestCase):
    HOST = {"host": "192.0.2.1", "port": 5038, "user": "admin", "password": "x"}

    async def test_failed_host_is_not_retried_right_away(self):
        pool = ami.AmiPool(retry_after=30)
        connect = mock.AsyncMock(side_effect=ami.AmiError("AMI connect failed"))
        with mock.patch.object(ami.AmiClient, "connect", connect):
            with self.assertRaises(ami.AmiError):
                await pool.call(self.HOST, mock.AsyncMock())
            with self.assertRaises(ami.AmiDown):
                await pool.call(self.HOST, mock.AsyncMock())
        self.assertEqual(connect.await_count, 1)

    async def test_retry_after_the_wait(self):
        pool = ami.AmiPool(retry_after=30)
        pool._down[ami.AmiPool.key(self.HOST)] = time.monotonic() - 31
        client = SimpleNamespace(alive=True)
        with mock.patch.object(ami.AmiClient, "connect", mock.AsyncMock(return_value=client)):
            self.assertEqual(await pool.call(self.HOST, mock.AsyncMock(return_value="ok")), "ok")
        self.assertEqual(pool._down, {})


class TailTests(unittest.TestCase):
    def test_reads_only_the_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "messages"
            path.write_text("".join(f"line {n}\n" for n in range(5000)))
            text = tail_lines(path, 3, block=64)
            self.assertEqual(text, "line 4997\nline 4998\nline 4999\n")
            self.assertEqual(tail_lines(path, 10_000).count("\n"), 5000)

    def test_empty_and_unterminated_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "messages"
            path.write_text("")
            self.assertEqual(tail_lines(path, 5), "")
            path.write_text("a\nb")
            self.assertEqual(tail_lines(path, 1), "b")


class FailureTrackingTests(unittest.TestCase):
    def test_stale_peers_are_dropped(self):
        now = time.time()
        engine = SimpleNamespace(login_failures={"old": [now - 900], "new": [now - 10]})
        self.assertEqual(_recent_failures(engine, "new", now), [now - 10])
        self.assertEqual(set(engine.login_failures), {"new"})


class WebHardeningTests(AioHTTPTestCase):
    async def get_application(self):
        settings = SimpleNamespace(public="read", monitored_ids=lambda: ["1998"], commands=[], has_roles=lambda: False)
        self.subscribed = []
        self.engine = SimpleNamespace(
            settings=settings,
            auth=SimpleNamespace(user_for_token=lambda token: None),
            hub=SimpleNamespace(
                add=lambda ws, transport=None: None,
                show_host=lambda ws: None,
                remove=lambda ws: None,
                snapshots={},
                subscribe=lambda ws, nodes: self.subscribed.append(nodes),
                replay=mock.AsyncMock(),
            ),
            run_command=mock.AsyncMock(return_value="OK"),
            record=lambda *args, **kwargs: None,
        )
        app = web.Application(middlewares=[headers, guard])
        app["engine"] = self.engine

        @web.middleware
        async def operator(request, handler):
            request["user"] = User("op", "operator", None)
            return await handler(request)

        async def page(_request):
            return web.Response(text="ok")

        app.router.add_get("/", page)
        app.router.add_get("/ws", websocket)
        sub = web.Application(middlewares=[operator])
        sub["engine"] = self.engine
        sub.router.add_post("/command", command)
        app.add_subapp("/op", sub)
        return app

    async def test_security_headers_are_sent(self):
        response = await self.client.get("/")
        for key, value in SECURITY_HEADERS.items():
            self.assertEqual(response.headers.get(key), value)
        self.assertIn("frame-ancestors 'self'", response.headers["Content-Security-Policy"])

    async def test_cross_site_websocket_is_rejected(self):
        response = await self.client.get("/ws", headers={"Origin": "https://evil.example"})
        self.assertEqual(response.status, 403)

    async def test_same_site_websocket_connects(self):
        host = f"{self.server.host}:{self.server.port}"
        socket = await self.client.ws_connect("/ws", headers={"Origin": f"http://{host}"})
        await socket.close()

    async def test_command_on_an_unconfigured_node_is_refused(self):
        body = {"node": "424242", "action": "connect", "target": "2000"}
        response = await self.client.post("/op/command", json=body)
        self.assertEqual(response.status, 403)
        self.engine.run_command.assert_not_awaited()
        response = await self.client.post("/op/command", json={**body, "node": "1998"})
        self.assertEqual(response.status, 200)
        self.engine.run_command.assert_awaited_once()

    async def test_custom_action_in_any_case_needs_a_listed_template(self):
        for action in ("CUSTOM", " Custom "):
            body = {"node": "1998", "action": action, "template": "rpt cmd @ ilink 6"}
            response = await self.client.post("/op/command", json=body)
            self.assertEqual(response.status, 403)
        self.engine.run_command.assert_not_awaited()

    async def test_websocket_skips_malformed_messages(self):
        host = f"{self.server.host}:{self.server.port}"
        socket = await self.client.ws_connect("/ws", headers={"Origin": f"http://{host}"})
        for payload in ([1, 2], "subscribe", 7, None):
            await socket.send_json(payload)
        await socket.send_json({"action": "subscribe", "nodes": {"1998": True}})
        await socket.send_json({"action": "subscribe", "nodes": "1998"})
        await socket.send_json({"action": "subscribe", "nodes": ["1998", "42"]})
        await socket.send_json({"action": "ping"})
        self.assertEqual(await socket.receive_json(timeout=2), {"type": "pong"})
        await socket.close()
        self.assertEqual(self.subscribed, [set(), set(), {"1998"}])


class ForwardedForTests(AioHTTPTestCase):
    async def get_application(self):
        from smelite.server import forwarded

        app = web.Application(middlewares=[forwarded])
        app["engine"] = SimpleNamespace(settings=SimpleNamespace(trusted_proxies={"127.0.0.1"}))

        async def peer(request):
            return web.Response(text=request.remote)

        app.router.add_get("/", peer)
        return app

    async def test_last_hop_of_repeated_headers_is_used(self):
        response = await self.client.get(
            "/", headers=[("X-Forwarded-For", "198.51.100.1"), ("X-Forwarded-For", "203.0.113.5, 192.0.2.7")],
        )
        self.assertEqual(await response.text(), "192.0.2.7")



class VerifyRaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = AuthStore(Path(self.tmp.name) / "smelite.db")
        self.auth.create_user("op", "old password", "operator")

    def tearDown(self):
        self.auth.close()
        self.tmp.cleanup()

    async def verify_while(self, change):
        real = asyncio.to_thread

        async def to_thread(func, *args):
            result = await real(func, *args)
            change()
            return result

        with mock.patch("smelite.auth.asyncio.to_thread", to_thread):
            return await self.auth.verify_async("op", "old password")

    async def test_reset_during_the_check_fails_the_old_password(self):
        self.assertIsNone(await self.verify_while(lambda: self.auth.set_password("op", "new password")))

    async def test_removed_during_the_check_fails(self):
        self.assertIsNone(await self.verify_while(lambda: self.auth.delete_user("op")))

    async def test_role_change_during_the_check_uses_the_current_row(self):
        user = await self.verify_while(lambda: self.auth.update_user("op", "viewer", ["1998"]))
        self.assertEqual((user.role, user.nodes), ("viewer", ("1998",)))


class ParallelLoginTests(AioHTTPTestCase):
    async def get_application(self):
        from smelite.server import account_password, login

        async def slow_wrong(name, password):
            await asyncio.sleep(0.05)
            return None if password != "right" else User(name, "operator", None)

        self.engine = SimpleNamespace(
            login_failures={},
            login_lockouts={},
            auth=SimpleNamespace(
                verify_async=slow_wrong,
                get_user=lambda name: None,
                set_password=lambda *args, **kwargs: None,
                create_session=lambda user: "token",
            ),
            record=lambda user, action, **fields: self.recorded.append(action),
        )
        self.recorded = []

        @web.middleware
        async def session(request, handler):
            request["user"] = User("op", "operator", None) if request.path == "/password" else None
            request["token"] = "t"
            return await handler(request)

        app = web.Application(middlewares=[session])
        app["engine"] = self.engine
        app.router.add_post("/login", login)
        app.router.add_post("/password", account_password)
        return app

    async def test_parallel_failures_each_count(self):
        responses = await asyncio.gather(*(
            self.client.post("/login", json={"username": "op", "password": "guess"}) for _ in range(20)
        ))
        statuses = sorted(response.status for response in responses)
        self.assertEqual(statuses.count(401), 8)
        self.assertEqual(statuses.count(429), 12)
        self.assertEqual(len(self.engine.login_failures["127.0.0.1"]), 8)
        self.assertEqual(self.recorded.count("login locked out"), 1)

    async def test_parallel_password_checks_each_count(self):
        responses = await asyncio.gather(*(
            self.client.post("/password", json={"current": "guess", "password": "x" * 8}) for _ in range(12)
        ))
        self.assertEqual(sorted(r.status for r in responses).count(403), 8)

    async def test_right_password_gives_its_slot_back(self):
        response = await self.client.post("/password", json={"current": "right", "password": "x" * 8})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.engine.login_failures.get("127.0.0.1"), [])

    async def test_login_does_not_wipe_earlier_failures(self):
        for _ in range(3):
            await self.client.post("/login", json={"username": "op", "password": "guess"})
        response = await self.client.post("/login", json={"username": "op", "password": "right"})
        self.assertEqual(response.status, 200)
        self.assertEqual(len(self.engine.login_failures["127.0.0.1"]), 3)


class PerNetworkLimitTests(AioHTTPTestCase):
    """The failed-attempt limiter counts IPv6 clients per /64 (arakasi1/sm-elite#64), through the real forwarded-for."""

    async def get_application(self):
        from smelite.server import account_password, forwarded, login

        async def verify(name, password):
            return User(name, "operator", None) if password == "right" else None

        self.engine = SimpleNamespace(
            settings=SimpleNamespace(trusted_proxies={"127.0.0.1", "::1"}),
            login_failures={},
            login_lockouts={},
            auth=SimpleNamespace(
                verify_async=verify,
                get_user=lambda name: None,
                set_password=lambda *args, **kwargs: None,
                create_session=lambda user: "token",
            ),
            record=lambda user, action, **fields: None,
        )

        @web.middleware
        async def session(request, handler):
            request["user"] = User("op", "operator", None) if request.path == "/password" else None
            request["token"] = "t"
            return await handler(request)

        app = web.Application(middlewares=[forwarded, session])
        app["engine"] = self.engine
        app.router.add_post("/login", login)
        app.router.add_post("/password", account_password)
        return app

    async def send(self, path, address, password="guess"):
        body = {"username": "op", "password": password} if path == "/login" else {"current": password, "password": "x" * 8}
        response = await self.client.post(path, json=body, headers={"X-Forwarded-For": address})
        return response.status

    async def test_login_failures_spread_over_a_64_share_the_limit(self):
        from smelite.server import FAILURE_LIMIT

        for index in range(FAILURE_LIMIT):
            self.assertEqual(await self.send("/login", f"2001:db8:1:2::{index + 1:x}"), 401)
        self.assertEqual(await self.send("/login", "2001:db8:1:2:abcd::1", "right"), 429)
        self.assertEqual(await self.send("/login", "2001:db8:1:3::1", "right"), 200)

    async def test_ipv4_keys_are_unchanged(self):
        await self.send("/login", "203.0.113.5")
        self.assertEqual(list(self.engine.login_failures), ["203.0.113.5"])

    async def test_password_changes_share_the_64_count_with_logins(self):
        from smelite.server import FAILURE_LIMIT

        for index in range(FAILURE_LIMIT):
            path = "/login" if index % 2 else "/password"
            self.assertIn(await self.send(path, f"2001:db8:1:2::{index + 1:x}"), (401, 403))
        self.assertEqual(await self.send("/password", "2001:db8:1:2::ff", "right"), 429)
        self.assertEqual(await self.send("/password", "2001:db8:9:9::1", "right"), 200)


class HelperStopTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_is_bounded_when_a_child_keeps_the_pipes(self):
        import os
        import signal

        from smelite.admin import _stop

        # The shell ignores SIGTERM, and its child keeps stdout open after SIGKILL,
        # like sudo and the root helper.
        proc = await asyncio.create_subprocess_exec(
            "sh", "-c", 'trap "" TERM; sleep 20; :',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
        )
        try:
            started = time.monotonic()
            await _stop(proc, wait=0.3)
            self.assertLess(time.monotonic() - started, 2)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    async def test_helper_timeout_raises_admin_error(self):
        from smelite.admin import AdminError, AdminTools

        tools = AdminTools(True, Path("/nonexistent"), Path("/nonexistent"), "/nonexistent")
        proc = mock.Mock(pid=1, terminate=mock.Mock(), kill=mock.Mock())
        proc.communicate = mock.AsyncMock(side_effect=asyncio.TimeoutError)
        proc.wait = mock.AsyncMock(return_value=0)
        with mock.patch("smelite.admin.asyncio.create_subprocess_exec", mock.AsyncMock(return_value=proc)):
            with self.assertRaises(AdminError):
                await tools.run_helper(["check"])
        proc.terminate.assert_called_once()


class RestartResultTests(unittest.IsolatedAsyncioTestCase):
    async def restart(self, error):
        from smelite.monitor import Engine

        engine = SimpleNamespace(run_command=mock.AsyncMock(side_effect=error))
        return await Engine.asterisk_action(engine, "asterisk_restart", "1998", "admin")

    async def test_drop_after_sending_counts_as_restarting(self):
        self.assertIn("restarting", await self.restart(ami.AmiError("AMI connection dropped")))

    async def test_no_connection_is_an_error(self):
        for error in (ami.AmiDown("down"), ami.AmiNotSent("AMI connect failed")):
            with self.assertRaises(ami.AmiNotSent):
                await self.restart(error)

    async def test_failed_connect_is_reported_as_not_sent(self):
        pool = ami.AmiPool()
        host = {"host": "192.0.2.1", "port": 5038, "user": "admin", "password": "x"}
        with mock.patch.object(ami.AmiClient, "connect", mock.AsyncMock(side_effect=ami.AmiError("refused"))):
            with self.assertRaises(ami.AmiNotSent):
                await pool.call(host, mock.AsyncMock())


class LongLineTailTests(unittest.TestCase):
    def test_few_newlines_in_many_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "messages"
            path.write_bytes(b"a" * 5000 + b"\n" + b"b" * 5000 + b"\n" + b"c" * 300)
            self.assertEqual(tail_lines(path, 2, block=64), "b" * 5000 + "\n" + "c" * 300)
            self.assertEqual(tail_lines(path, 5, block=64).count("\n"), 2)


def confirm_request(verify, failures=None, remote="192.0.2.9"):
    engine = SimpleNamespace(auth=SimpleNamespace(verify_async=verify), login_failures={} if failures is None else failures)
    return SimpleNamespace(app={"engine": engine}, remote=remote)


class DemotedConfirmTests(unittest.IsolatedAsyncioTestCase):
    async def test_demoted_during_the_check_is_refused(self):
        from smelite.server import _confirm_password

        async def demoted(name, password):
            return User(name, "operator", None)

        with self.assertRaises(web.HTTPForbidden) as caught:
            await _confirm_password(confirm_request(demoted), User("admin", "admin", None), {"password": "right"})
        self.assertIn("admin required", caught.exception.text)

    async def test_still_admin_is_confirmed(self):
        from smelite.server import _confirm_password

        async def still_admin(name, password):
            return User(name, "admin", None)

        request = confirm_request(still_admin, {"192.0.2.9": [time.time() - 5]})
        await _confirm_password(request, User("admin", "admin", None), {"password": "right"})
        self.assertEqual(len(request.app["engine"].login_failures["192.0.2.9"]), 1)

    async def test_wrong_passwords_are_limited(self):
        from smelite.server import FAILURE_LIMIT, _confirm_password

        verify = mock.AsyncMock(return_value=None)
        request = confirm_request(verify)
        for _ in range(FAILURE_LIMIT):
            with self.assertRaises(web.HTTPForbidden):
                await _confirm_password(request, User("admin", "admin", None), {"password": "guess"})
        with self.assertRaises(web.HTTPTooManyRequests):
            await _confirm_password(request, User("admin", "admin", None), {"password": "guess"})
        self.assertEqual(verify.await_count, FAILURE_LIMIT)

    async def test_wrong_passwords_from_one_64_share_the_limit(self):
        from smelite.server import FAILURE_LIMIT, _confirm_password

        verify = mock.AsyncMock(return_value=None)
        failures = {}
        admin = User("admin", "admin", None)
        for index in range(FAILURE_LIMIT):
            with self.assertRaises(web.HTTPForbidden):
                await _confirm_password(confirm_request(verify, failures, f"2001:db8:1:2::{index + 1:x}"), admin, {"password": "guess"})
        with self.assertRaises(web.HTTPTooManyRequests):
            await _confirm_password(confirm_request(verify, failures, "2001:db8:1:2::ff"), admin, {"password": "guess"})
        with self.assertRaises(web.HTTPForbidden):
            await _confirm_password(confirm_request(verify, failures, "2001:db8:1:3::1"), admin, {"password": "guess"})


class SnapshotSocket:
    def __init__(self):
        self.sent = []
        self.published = asyncio.Event()

    async def send_json(self, payload):
        self.sent.append(payload)
        if payload["type"] == "snapshot":
            self.published.set()

    def nodes(self):
        return [item["data"]["node"] for item in self.sent if item["type"] == "snapshot"]


class PollGroupIsolationTests(unittest.IsolatedAsyncioTestCase):
    def engine(self):
        from smelite.config import NodeConfig, Settings
        from smelite.monitor import Engine

        nodes = [
            NodeConfig(node=node, host="demo", port=0, user="demo", password="", poll_interval=0.4)
            for node in ("1998", "1999")
        ]
        engine = Engine(Settings(demo=True, nodes=nodes), auth=None, directory=None)
        socket = SnapshotSocket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, {"1998", "1999"})
        return engine, socket

    async def test_other_host_finishes_and_publishes_when_one_fails(self):
        from smelite import demo

        engine, socket = self.engine()

        async def poll_node(node_id):
            if node_id == "1998":
                await asyncio.sleep(0)
                raise RuntimeError("history store failed")
            # Still mid-request when the other host fails.
            await asyncio.sleep(0.05)
            return demo.snapshot(node_id)

        engine._poll_node = poll_node
        task = asyncio.create_task(engine._poll_loop())
        try:
            with self.assertLogs("smelite", "ERROR") as logged:
                await asyncio.wait_for(socket.published.wait(), 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(socket.nodes(), ["1999"])
        self.assertIn("1998", logged.output[0])

    async def test_failing_host_is_held_off_while_the_others_keep_their_pace(self):
        from smelite import demo

        engine, socket = self.engine()
        polls = {"1998": 0, "1999": 0}
        healthy_twice = asyncio.Event()

        async def poll_node(node_id):
            polls[node_id] += 1
            if node_id == "1998":
                raise RuntimeError("history store failed")
            if polls["1999"] >= 2:
                healthy_twice.set()
            return demo.snapshot(node_id)

        engine._poll_node = poll_node
        task = asyncio.create_task(engine._poll_loop())
        try:
            with self.assertLogs("smelite", "ERROR") as logged:
                await asyncio.wait_for(healthy_twice.wait(), 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertGreaterEqual(polls["1999"], 2)
        self.assertEqual(polls["1998"], 1)
        self.assertEqual(len(logged.records), 1)

    async def test_close_cancels_a_host_parked_mid_request(self):
        engine, _socket = self.engine()
        engine.directory = SimpleNamespace(rows={})
        parked, cancelled = asyncio.Event(), asyncio.Event()

        async def poll_node(node_id):
            parked.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        engine._poll_node = poll_node
        await engine.start()
        await asyncio.wait_for(parked.wait(), 2)
        with self.assertNoLogs("smelite", "ERROR"):
            await asyncio.wait_for(engine.close(), 1)
        self.assertTrue(cancelled.is_set())
        self.assertTrue(all(task.cancelled() for task in engine._tasks))


class ScheduleLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_pass_is_logged_and_the_next_pass_runs(self):
        from datetime import datetime

        from smelite import monitor
        from smelite.config import Settings
        from smelite.monitor import Engine

        schedule = mock.Mock()
        engine = Engine(Settings(demo=True), auth=None, directory=None, schedule=schedule)

        def jobs():
            if schedule.jobs.call_count == 1:
                raise RuntimeError("schedule store failed")
            engine.stop.set()
            return []

        windows = []

        def due(last, now):
            windows.append((last, now))
            return [datetime(2026, 1, 1, 12, 0)]

        schedule.jobs.side_effect = jobs
        real_sleep = asyncio.sleep
        with (
            mock.patch.object(monitor.asyncio, "sleep", lambda _seconds: real_sleep(0)),
            mock.patch.object(monitor, "due_minutes", due),
            self.assertLogs("smelite", "ERROR") as logged,
        ):
            await asyncio.wait_for(engine._schedule_loop(), 2)
        self.assertEqual(schedule.jobs.call_count, 2)
        # A failed minute is not advanced past, so the next pass can retry it.
        self.assertLess(windows[1][0], windows[0][1])
        self.assertEqual(len(logged.records), 1)
        self.assertIn("schedule", logged.output[0])


if __name__ == "__main__":
    unittest.main()


class HealthHostFactsTests(AioHTTPTestCase):
    """GET /api/health: with public = none, someone who isn't logged in gets no host facts."""

    public = "none"

    async def get_application(self):
        settings = SimpleNamespace(public=self.public, demo=True)
        engine = SimpleNamespace(
            settings=settings,
            auth=SimpleNamespace(user_for_token=lambda token: User("op", "viewer", None) if token == "good" else None),
            hub=SimpleNamespace(wanted=lambda: {"1990"}),
        )
        app = web.Application(middlewares=[headers, guard])
        app["engine"] = engine
        app.router.add_get("/api/health", health)
        return app

    async def reply(self, cookie=None):
        sent = {"Cookie": f"smelite={cookie}"} if cookie else {}
        response = await self.client.get("/api/health", headers=sent)
        self.assertEqual(response.status, 200)
        return await response.json()

    async def test_none_hides_host_from_anonymous_and_keeps_the_rest(self):
        reply = await self.reply()
        self.assertNotIn("host", reply)
        self.assertEqual((reply["ok"], reply["demo"], reply["watching"]), (True, True, ["1990"]))

    async def test_none_gives_host_to_a_logged_in_user(self):
        self.assertIn("host", await self.reply("good"))


class HealthHostFactsReadTests(HealthHostFactsTests):
    public = "read"

    async def test_none_hides_host_from_anonymous_and_keeps_the_rest(self):
        self.assertIn("host", await self.reply())


class SocketSnapshotTests(AioHTTPTestCase):
    """What a page receives on /ws: host vars stay on the server, live or replayed."""

    SNAPSHOT = {
        "node": "1998",
        "online": True,
        "vars": {"cpu_temp": "41", "ALERT": "Flood Watch", "WX": "Rain", "DISK": "40%"},
        "status": {"alert": [{"text": "Flood Watch"}], "wx": "Rain", "temp": {"text": "41"}, "load": "0.1", "disk": "40%", "uptime": "3d"},
        "conns": [{"node": "1990", "ip": "203.0.113.9"}],
    }

    async def get_application(self):
        settings = SimpleNamespace(public="read", monitored_ids=lambda: ["1998"], commands=[], has_roles=lambda: False)
        self.hub = Hub()
        engine = SimpleNamespace(settings=settings, auth=SimpleNamespace(user_for_token=lambda token: None), hub=self.hub)
        app = web.Application(middlewares=[headers, guard])
        app["engine"] = engine
        app.router.add_get("/ws", websocket)
        return app

    async def snapshot_on(self, ws):
        while True:
            message = await ws.receive_json(timeout=5)
            if message["type"] == "snapshot":
                return message["data"]

    async def test_snapshots_carry_no_vars_live_or_replayed(self):
        snapshot = {**self.SNAPSHOT, "conns": [dict(c) for c in self.SNAPSHOT["conns"]]}
        await self.hub.publish_node(snapshot)
        async with self.client.ws_connect("/ws") as ws:
            await ws.send_json({"action": "subscribe", "nodes": ["1998"]})
            replayed = await self.snapshot_on(ws)
            await self.hub.publish_node(snapshot)
            live = await self.snapshot_on(ws)
        for data in (replayed, live):
            self.assertNotIn("vars", data)
            self.assertEqual(data["status"], {"alert": [{"text": "Flood Watch"}], "wx": "Rain"})
        # The server's own copy still has them for its other readers.
        self.assertEqual(snapshot["vars"]["ALERT"], "Flood Watch")
        self.assertEqual(snapshot["status"]["disk"], "40%")
