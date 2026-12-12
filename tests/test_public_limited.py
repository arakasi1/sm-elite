"""public = limited (fork feature): what someone who isn't logged in receives, through the HTTP app."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import WSServerHandshakeError, web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.airtime import TxCounters
from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import NodeConfig, load_settings
from smelite.history import HistoryStore, Keyup
from smelite.limited_view import SOCKETS_PER_ADDRESS
from smelite.monitor import Engine
from smelite.server import bootstrap, forwarded, guard, headers, health, heard, websocket
from smelite.server import favorites_get, favorites_watch, sessions_csv, sessions_list
from smelite.sessions import SessionStore
from smelite.statspage import stats_page
from smelite.totals import TotalsStore

HUB_DEMO = Path(__file__).resolve().parent.parent / "config" / "hub-demo" / "smelite.ini"
STOCK = Path(__file__).resolve().parent.parent / "config" / "smelite.ini"
PARTNER_HUB = "1997"  # the hub demo's made-up partner hub, the one node with an operator tag
LEFT_OUT = {"admin_tools", "needs_setup", "setup_code_file"}


class PublicSettingTests(unittest.TestCase):
    def load(self, value):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text(f"[server]\npublic = {value}\n", encoding="utf-8")
            return load_settings(path).public

    def test_limited_is_accepted_and_unknown_values_still_fall_back_to_read(self):
        self.assertEqual(self.load("limited"), "limited")
        self.assertEqual(self.load(" Limited "), "limited")
        self.assertEqual(self.load("none"), "none")
        self.assertEqual(self.load("bogus"), "read")


class SiteApp:
    """The real middlewares and handlers on a real site (not demo mode), asked as each client under each public value."""

    def settings(self):
        return load_settings(HUB_DEMO)

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = self.settings()
        settings.demo = False
        settings.data_dir = data
        settings.sessions_enabled = False
        self.auth = AuthStore(data / "smelite.db")
        self.engine = Engine(settings, auth=self.auth, directory=NodeDirectory(data / "astdb.txt", data / "private.txt", "", 15))
        # The real middlewares and handlers; create_app would also start polling.
        app = web.Application(middlewares=[forwarded, headers, guard])
        app["engine"] = self.engine
        app.router.add_get("/api/bootstrap", bootstrap)
        app.router.add_get("/api/health", health)
        app.router.add_get("/api/heard", heard)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.auth.close()
        self.tmp.cleanup()

    def log_in(self, role):
        self.auth.create_user(role, "long-password", role)
        return self.auth.create_session(self.auth.get_user(role))

    async def ask(self, path, public, token=None):
        self.engine.settings.public = public
        response = await self.client.get(path, headers={"Cookie": f"smelite={token}"} if token else {})
        return response.status, await response.json()


class LimitedAppTests(SiteApp, AioHTTPTestCase):
    """The hub demo's nodes, with the partner hub's operator tag."""

    async def test_not_logged_in_gets_no_operator_tags_or_setup_and_helper_facts(self):
        status, reply = await self.ask("/api/bootstrap", "limited")
        self.assertEqual(status, 200)
        self.assertFalse(LEFT_OUT & set(reply), reply.keys())
        self.assertEqual([node for node in reply["nodes"] if "operator" in node], [])
        # What the page needs for cards, the network strip, Last heard and Stats stays.
        self.assertIn(PARTNER_HUB, [node["id"] for node in reply["nodes"]])
        self.assertTrue(all({"id", "label", "role"} <= set(node) for node in reply["nodes"]))
        self.assertEqual((reply["public"], reply["network"], reply["user"]), ("limited", True, None))

    async def test_read_still_gives_the_same_to_someone_not_logged_in(self):
        status, reply = await self.ask("/api/bootstrap", "read")
        self.assertEqual(status, 200)
        self.assertEqual(set(reply), {
            "title", "callsign", "location", "welcome", "demo", "public", "needs_setup", "setup_code_file",
            "admin_tools", "dvswitch", "user", "nodes", "network", "sessions", "stats_page", "groups",
            "favorites", "commands", "site_theme", "disconnect_first_default",
        })
        self.assertEqual(reply["needs_setup"], True)
        self.assertEqual(reply["setup_code_file"], str(Path(self.tmp.name) / "setup-code"))
        self.assertIs(reply["admin_tools"], False)
        tags = {node["id"]: node["operator"] for node in reply["nodes"]}
        self.assertEqual(tags[PARTNER_HUB], "VRA")
        self.assertEqual(set(tags.values()), {"", "VRA"})

    async def test_not_logged_in_gets_ok_without_host_facts(self):
        status, reply = await self.ask("/api/health", "limited")
        self.assertEqual(status, 200)
        self.assertNotIn("host", reply)
        self.assertEqual((reply["ok"], reply["demo"]), (True, False))
        self.assertIn("watching", reply)
        status, reply = await self.ask("/api/health", "read")
        self.assertIn("host", reply)

    async def test_logged_in_users_get_what_read_gives_them(self):
        for role in ("viewer", "operator", "admin"):
            token = self.log_in(role)
            _, limited = await self.ask("/api/bootstrap", "limited", token)
            _, read = await self.ask("/api/bootstrap", "read", token)
            self.assertEqual(limited.pop("public"), "limited")
            read.pop("public")
            self.assertEqual(limited, read, role)
            self.assertEqual(limited["user"]["role"], role)
            self.assertTrue(LEFT_OUT <= set(limited), role)
            self.assertIn((PARTNER_HUB, "VRA"), [(node["id"], node["operator"]) for node in limited["nodes"]])
            _, reply = await self.ask("/api/health", "limited", token)
            self.assertIn("host", reply, role)

    async def test_limited_keeps_the_live_apis_open_like_read(self):
        status, _ = await self.ask("/api/heard", "limited")
        self.assertEqual(status, 200)
        status, _ = await self.ask("/api/heard", "none")
        self.assertEqual(status, 401)


class HistoryApp(SiteApp):
    """The hub demo with connection history on and its favorites file, plus the live connection."""

    NODE = "1990"

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = self.settings()
        settings.demo = False
        settings.data_dir = data
        settings.sessions_enabled = True
        self.auth = AuthStore(data / "smelite.db")
        self.store = SessionStore(data / "sessions.db")
        self.engine = Engine(
            settings, auth=self.auth, directory=NodeDirectory(data / "astdb.txt", data / "private.txt", "", 15), sessions=self.store,
        )
        app = web.Application(middlewares=[forwarded, headers, guard])
        app["engine"] = self.engine
        app.router.add_get("/api/bootstrap", bootstrap)
        app.router.add_get("/api/sessions", sessions_list)
        app.router.add_get("/api/sessions.csv", sessions_csv)
        app.router.add_get("/api/favorites", favorites_get)
        app.router.add_post("/api/favorites/watch", favorites_watch)
        app.router.add_get("/ws", websocket)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.store.close()

    async def call(self, method, path, body, public, token=None):
        """Status and body text, so the CSV compares like the JSON answers."""
        self.engine.settings.public = public
        response = await self.client.request(method, path, json=body, headers={"Cookie": f"smelite={token}"} if token else {})
        return response.status, await response.text()

    async def open(self, public, token=None):
        """A subscribed socket and every message of its replay. The replay is sent before the pong."""
        self.engine.settings.public = public
        socket = await self.client.ws_connect("/ws", headers={"Cookie": f"smelite={token}"} if token else {})
        await socket.send_json({"action": "subscribe", "nodes": [self.NODE]})
        await socket.send_json({"action": "ping"})
        return socket, await self.read_until(socket, {"type": "pong"})

    async def read_until(self, socket, last):
        types = []
        while True:
            message = await socket.receive_json(timeout=5)
            types.append(message["type"])
            if message == last:
                return types


class HistoryAndFavoritesTests(HistoryApp, AioHTTPTestCase):
    """What limited keeps from someone not logged in over HTTP: connection history and favorites."""

    LOGIN_ONLY = (
        ("GET", "/api/sessions", None),
        ("GET", "/api/sessions.csv", None),
        ("GET", "/api/favorites", None),
        ("POST", "/api/favorites/watch", {"file": "favorites.ini"}),
    )

    async def test_not_logged_in_is_refused_history_and_favorites_with_limited(self):
        for method, path, body in self.LOGIN_ONLY:
            status, _ = await self.call(method, path, body, "read")
            self.assertEqual(status, 200, path)
            status, text = await self.call(method, path, body, "limited")
            self.assertEqual(status, 401, path)
            self.assertEqual(json.loads(text), {"error": "login required"}, path)
        # Writing favorites already needed an operator account; with limited the refusal comes first.
        for method in ("POST", "DELETE"):
            status, text = await self.call(method, "/api/favorites", {"node": "1990"}, "limited")
            self.assertEqual((status, json.loads(text)), (401, {"error": "login required"}), method)

    async def test_refusal_does_not_tell_whether_history_is_on_or_a_file_exists(self):
        self.engine.sessions = None
        for method, path, body in (("GET", "/api/sessions", None), ("GET", "/api/sessions.csv", None),
                                   ("GET", "/api/favorites?file=missing.ini", None),
                                   ("POST", "/api/favorites/watch", {"file": "missing.ini"})):
            status, text = await self.call(method, path, body, "limited")
            self.assertEqual((status, json.loads(text)), (401, {"error": "login required"}), path)

    async def test_startup_data_has_history_off_and_no_favorites_files_with_limited(self):
        _, read = await self.ask("/api/bootstrap", "read")
        self.assertEqual((read["sessions"], read["favorites"]), (True, ["favorites.ini"]))
        _, limited = await self.ask("/api/bootstrap", "limited")
        self.assertEqual((limited["sessions"], limited["favorites"]), (False, []))

    async def test_logged_in_users_get_history_and_favorites_as_with_read(self):
        for role in ("viewer", "operator"):
            token = self.log_in(role)
            for method, path, body in self.LOGIN_ONLY:
                limited = await self.call(method, path, body, "limited", token)
                read = await self.call(method, path, body, "read", token)
                self.assertEqual(limited[0], 200, (role, path))
                if path.endswith(".csv"):
                    # The download's name carries the time; the rows are what matter.
                    self.assertEqual(limited[1], read[1], (role, path))
                else:
                    self.assertEqual(json.loads(limited[1]), json.loads(read[1]), (role, path))
            _, reply = await self.ask("/api/bootstrap", "limited", token)
            self.assertEqual((reply["sessions"], reply["favorites"]), (True, ["favorites.ini"]), role)


class LiveFavoritesActivityTests(HistoryApp, AioHTTPTestCase):
    """Favorites activity (the socket's ``stats`` messages) on connect and later, for each kind of socket."""

    async def live(self, sockets):
        """The types each socket got from a favorites activity sample, up to a counters update everyone gets."""
        await self.engine.hub.publish_stats({"node": "1991", "busy_pct": 12, "links": 3})
        today = {"type": "today", "data": {"day": "sample"}}
        await self.engine.hub.publish_today(today["data"])
        return [await self.read_until(socket, today) for socket in sockets]

    async def test_not_logged_in_gets_no_favorites_activity_with_limited_on_connect_or_later(self):
        await self.engine.hub.publish_stats({"node": self.NODE, "busy_pct": 5, "links": 1})
        anonymous, replayed = await self.open("limited")
        viewer, viewer_replayed = await self.open("limited", self.log_in("viewer"))
        self.assertNotIn("stats", replayed)
        self.assertIn("stats", viewer_replayed)
        live, viewer_live = await self.live([anonymous, viewer])
        self.assertEqual(live, ["today"])
        self.assertEqual(viewer_live, ["stats", "today"])
        for socket in (anonymous, viewer):
            await socket.close()

    async def test_read_and_logged_in_sockets_get_favorites_activity_as_before(self):
        await self.engine.hub.publish_stats({"node": self.NODE, "busy_pct": 5, "links": 1})
        sockets = []
        for public, token in (("read", None), ("read", self.log_in("viewer")), ("limited", self.log_in("operator"))):
            socket, replayed = await self.open(public, token)
            self.assertIn("stats", replayed, (public, token))
            sockets.append(socket)
        self.assertEqual(await self.live(sockets), [["stats", "today"]] * 3)
        for socket in sockets:
            await socket.close()


class LiveRxLevelTests(HistoryApp, AioHTTPTestCase):
    """The RX level meter (arakasi1/sm-elite#36) is live activity: limited sends it to everyone, like read."""

    async def test_every_socket_watching_the_repeater_gets_its_rx_level(self):
        sockets = []
        for public, token in (("limited", None), ("read", None), ("limited", self.log_in("viewer"))):
            socket, _replayed = await self.open(public, token)
            sockets.append(socket)
        level = {"type": "rx_level", "node": self.NODE, "data": {"peak": -2.1, "avg": -32.0, "min": -60.0, "max": -12.0, "clips": 0,
                                                                    "floor": -60.0}}
        await self.engine.hub.publish_rx_level(self.NODE, level["data"])
        cleared = {"type": "rx_level", "node": self.NODE, "data": None}
        await self.engine.hub.publish_rx_level(self.NODE, None)
        for socket in sockets:
            self.assertEqual(await socket.receive_json(timeout=5), level)
            self.assertEqual(await socket.receive_json(timeout=5), cleared)
            await socket.close()


class LiveRepeaterHealthTests(HistoryApp, AioHTTPTestCase):
    """Repeaters' health dots (arakasi1/sm-elite#49) follow the header pill: only pages that may see host figures."""

    HEALTH = {"temp_c": 67.2, "load": [0.88, 0.71, 0.66], "cores": 4, "disk_pct": 61, "uptime": "6 days",
              "levels": {"temp": "warn", "load": "ok", "disk": "ok", "level": "warn"}}

    async def live(self, sockets):
        """The types each socket got from a health dot change, up to a counters update everyone gets."""
        await self.engine.hub.publish_repeater_health(self.NODE, {**self.HEALTH, "disk_pct": 62})
        today = {"type": "today", "data": {"day": "sample"}}
        await self.engine.hub.publish_today(today["data"])
        return [await self.read_until(socket, today) for socket in sockets]

    async def test_not_logged_in_gets_no_dot_with_limited_on_connect_or_later(self):
        await self.engine.hub.publish_repeater_health(self.NODE, self.HEALTH)
        anonymous, replayed = await self.open("limited")
        self.assertNotIn("repeater_health", replayed)
        self.assertEqual(await self.live([anonymous]), [["today"]])
        await anonymous.close()
        _, startup = await self.ask("/api/bootstrap", "limited")
        self.assertNotIn("67.2", json.dumps(startup))

    async def test_read_and_logged_in_sockets_get_the_dot(self):
        await self.engine.hub.publish_repeater_health(self.NODE, self.HEALTH)
        sockets = []
        for public, token in (("read", None), ("limited", self.log_in("viewer")), ("read", self.log_in("operator"))):
            socket, replayed = await self.open(public, token)
            self.assertIn("repeater_health", replayed, (public, token))
            sockets.append(socket)
        self.assertEqual(await self.live(sockets), [["repeater_health", "today"]] * 3)
        for socket in sockets:
            await socket.close()

    async def test_the_dot_carries_the_summary_only(self):
        await self.engine.hub.publish_repeater_health(self.NODE, self.HEALTH)
        self.engine.settings.public = "read"
        socket = await self.client.ws_connect("/ws")
        await socket.send_json({"action": "subscribe", "nodes": [self.NODE]})
        while (message := await socket.receive_json(timeout=5))["type"] != "repeater_health":
            pass
        self.assertEqual(message, {"type": "repeater_health", "node": self.NODE, "data": self.HEALTH})
        await socket.close()


class LiveLastOverTests(SiteApp, AioHTTPTestCase):
    """A hub link's last over (arakasi1/sm-elite#73) is live activity, as open as Last heard: limited sends it to everyone."""

    HUB, OUTSIDE = "1993", "1981"

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = self.settings()
        settings.demo = False
        settings.data_dir = data
        settings.sessions_enabled = False
        self.auth = AuthStore(data / "smelite.db")
        self.history = HistoryStore(data / "history.db")
        self.engine = Engine(settings, auth=self.auth, directory=NodeDirectory(data / "astdb.txt", data / "private.txt", "", 15),
                             history=self.history)
        quiet = {"node": self.OUTSIDE, "desc": "", "state": "ESTABLISHED", "ptt": False, "since_key": -1, "since_unkey": -1}

        async def answer(node_id):
            return {"node": node_id, "online": True, "rx_keyed": False, "conns": [quiet] if node_id == self.HUB else []}

        self.engine._poll_node = answer
        app = web.Application(middlewares=[forwarded, headers, guard])
        app["engine"] = self.engine
        app.router.add_get("/ws", websocket)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.history.close()

    async def test_not_logged_in_gets_the_last_over_with_limited(self):
        self.history.add(Keyup(node=self.HUB, source=self.OUTSIDE, desc="", started=5996.0, ended=6000.0))
        await self.engine._poll_group([self.HUB], {self.HUB})
        for public in ("limited", "read"):
            self.engine.settings.public = public
            socket = await self.client.ws_connect("/ws")
            await socket.send_json({"action": "subscribe", "nodes": [self.HUB]})
            while (message := await socket.receive_json(timeout=5))["type"] != "network_view":
                pass
            self.assertEqual(message["data"]["last_over"][self.HUB], {self.OUTSIDE: 6000.0}, public)
            await socket.close()


class OnAirTests(SiteApp, AioHTTPTestCase):
    """Each repeater's On air time on its tile (arakasi1/sm-elite#68) is live activity: limited sends it to everyone."""

    REPEATER = "1990"

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = self.settings()
        settings.demo = False
        settings.data_dir = data
        settings.sessions_enabled = False
        self.auth = AuthStore(data / "smelite.db")
        self.totals = TotalsStore(data / "totals.db")
        self.engine = Engine(settings, auth=self.auth, directory=NodeDirectory(data / "astdb.txt", data / "private.txt", "", 15),
                             totals=self.totals)
        app = web.Application(middlewares=[forwarded, headers, guard])
        app["engine"] = self.engine
        app.router.add_get("/api/bootstrap", bootstrap)
        app.router.add_get("/ws", websocket)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.totals.close()

    async def air(self, *readings):
        """app_rpt readings of the repeater's TX time today, a second apart up to now, then the minute's flush."""
        now = time.time()
        for index, seconds in enumerate(readings):
            self.engine.daily.observe_air(self.REPEATER, TxCounters(seconds, seconds), now - (len(readings) - 1 - index))
        await self.engine._flush_totals(force=True)

    async def test_not_logged_in_gets_on_air_with_limited_in_startup_data_on_connect_and_later(self):
        await self.air(600.0, 642.5)
        _, startup = await self.ask("/api/bootstrap", "limited")
        self.assertEqual(startup["today"]["nodes"][self.REPEATER]["tx_seconds"], 42.5)
        self.engine.settings.public = "limited"
        socket = await self.client.ws_connect("/ws")
        await socket.send_json({"action": "subscribe", "nodes": [self.REPEATER]})
        while (message := await socket.receive_json(timeout=5))["type"] != "today":
            pass
        self.assertEqual(message["data"]["nodes"][self.REPEATER]["tx_seconds"], 42.5)
        await self.air(652.5)
        while (message := await socket.receive_json(timeout=5))["type"] != "today":
            pass
        self.assertEqual(message["data"]["nodes"][self.REPEATER]["tx_seconds"], 52.5)
        await socket.close()


class NetsTests(SiteApp, AioHTTPTestCase):
    """Nets (arakasi1/sm-elite#71) are counts like QSOs: limited sends them to everyone, on the socket and the Stats page."""

    HUB, RIDGE = "1993", "1990"

    async def get_application(self):
        app = await super().get_application()
        self.totals = TotalsStore(Path(self.tmp.name) / "totals.db")
        self.engine.settings.timezone = "UTC"
        self.engine.settings.net_minutes = 30.0  # the default; the hub demo sets less
        self.engine.daily = self.engine._daily(self.totals)
        app.router.add_get("/api/stats", stats_page)
        app.router.add_get("/ws", websocket)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.totals.close()

    async def test_not_logged_in_gets_the_nets_with_limited(self):
        # Midday UTC, the totals' zone here; the hub demo's QSOs end after 15 s of quiet.
        now = (time.time() // 86400) * 86400 + 12 * 3600
        start = now - 41 * 60
        overs = [Keyup(node=self.RIDGE, source="local", desc="", started=start + offset, ended=start + offset + 5).as_dict()
                 for offset in range(0, 40 * 60, 10)]
        self.engine.daily.count([], [{**item, "hubs": [self.HUB], "kerchunk": False} for item in overs])
        await self.engine._publish_today(now)
        with mock.patch("time.time", return_value=now):
            status, reply = await self.ask("/api/stats?period=day", "limited")
        self.assertEqual(status, 200, reply)
        self.assertEqual((reply["current"]["total"][self.HUB]["nets"], reply["net_minutes"]), (1, 30))
        self.assertEqual(reply["current"]["total"][self.RIDGE]["nets"], 1)
        with mock.patch("time.time", return_value=now):
            _, startup = await self.ask("/api/bootstrap", "limited")
        self.assertEqual((startup["today"]["nodes"][self.HUB]["nets"], startup["today"]["net_minutes"]), (1, 30))
        socket = await self.client.ws_connect("/ws")
        await socket.send_json({"action": "subscribe", "nodes": [self.HUB]})
        while (message := await socket.receive_json(timeout=5))["type"] != "today":
            pass
        self.assertEqual(message["data"]["nodes"][self.HUB]["nets"], 1)
        self.assertEqual(message["data"]["net_minutes"], 30)
        await socket.close()


class NoRolesHistoryTests(HistoryApp, AioHTTPTestCase):
    """A site with no role keys: read still shares history and favorites; limited keeps them the same way."""

    NODE = "1998"

    def settings(self):
        return NoRolesSiteTests.settings(self)

    async def test_read_is_unchanged_and_limited_keeps_history_and_favorites(self):
        await self.engine.hub.publish_stats({"node": "1998", "busy_pct": 5, "links": 1})
        _, read = await self.ask("/api/bootstrap", "read")
        self.assertEqual((read["sessions"], read["favorites"]), (True, ["favorites.ini"]))
        _, limited = await self.ask("/api/bootstrap", "limited")
        self.assertEqual((limited["sessions"], limited["favorites"]), (False, []))
        for method, path, body in HistoryAndFavoritesTests.LOGIN_ONLY:
            self.assertEqual((await self.call(method, path, body, "read"))[0], 200, path)
            self.assertEqual((await self.call(method, path, body, "limited"))[0], 401, path)
        sockets = []
        for public, expected in (("read", True), ("limited", False)):
            socket, replayed = await self.open(public)
            self.assertEqual("stats" in replayed, expected, public)
            sockets.append(socket)
        for socket in sockets:
            await socket.close()


class NoRolesSiteTests(SiteApp, AioHTTPTestCase):
    """A site with no role keys (the stock demo's nodes): read is unchanged, limited trims the same keys."""

    def settings(self):
        settings = load_settings(STOCK)
        settings.nodes = [
            NodeConfig(node="1998", host="demo", port=0, user="demo", password="", voters=["1998"], label="Demo repeater"),
            NodeConfig(node="1999", host="demo", port=0, user="demo", password="", label="Second demo"),
        ]
        return settings

    async def test_read_is_unchanged_and_limited_leaves_out_the_same_keys(self):
        _, read = await self.ask("/api/bootstrap", "read")
        self.assertTrue(LEFT_OUT <= set(read))
        self.assertEqual([(node["id"], node["operator"]) for node in read["nodes"]], [("1998", ""), ("1999", "")])
        self.assertIn("host", (await self.ask("/api/health", "read"))[1])
        _, limited = await self.ask("/api/bootstrap", "limited")
        self.assertFalse(LEFT_OUT & set(limited))
        self.assertEqual([set(node) & {"operator"} for node in limited["nodes"]], [set(), set()])
        self.assertNotIn("host", (await self.ask("/api/health", "limited"))[1])


class LinkClassTests(SiteApp, AioHTTPTestCase):
    """Class tags (arakasi1/sm-elite#72) are how the network is used: limited sends them to everyone, operator tags
    still not. Membership isn't a login. Connection history is off here, so nobody who dialed in is a Member."""

    HUB, NET, VISITOR = "1993", "1983", "1984"

    async def get_application(self):
        app = await super().get_application()
        self.history = HistoryStore(Path(self.tmp.name) / "history.db")
        self.engine.history = self.history
        self.engine.settings.history_enabled = True
        polls = {}

        async def poll_node(node):
            return polls.get(node) or {"node": node, "online": True, "conns": []}

        self.polls = polls
        self.engine._poll_node = poll_node
        app.router.add_get("/ws", websocket)
        return app

    async def asyncTearDown(self):
        self.history.close()
        await super().asyncTearDown()

    @staticmethod
    def conn(node, direction, ptt=False):
        return {"node": node, "desc": "", "direction": direction, "elapsed": "00:01:00", "state": "ESTABLISHED",
                "mode": "Transceive", "ptt": ptt, "since_key": 1 if ptt else -1, "since_unkey": -1}

    async def test_not_logged_in_gets_class_tags_on_hub_rows_and_in_last_heard_with_limited(self):
        self.polls[self.HUB] = {"node": self.HUB, "online": True, "conns": [
            self.conn(PARTNER_HUB, "IN"), self.conn(self.VISITOR, "IN"), self.conn(self.NET, "OUT", ptt=True),
        ]}
        await self.engine._poll_group([self.HUB], set(self.engine.settings.monitored_ids()))
        self.engine.settings.public = "limited"
        socket = await self.client.ws_connect("/ws")
        await socket.send_json({"action": "subscribe", "nodes": [self.HUB]})
        while (message := await socket.receive_json(timeout=5))["type"] != "snapshot":
            pass
        await socket.close()
        classes = {row["node"]: row["class"] for row in message["data"]["conns"]}
        self.assertEqual(classes, {PARTNER_HUB: "partner", self.VISITOR: "visitor", self.NET: "linked"})
        _, heard = await self.ask(f"/api/heard?nodes={self.HUB}", "limited")
        self.assertEqual([(item["source"], item["class"]) for item in heard["live"]], [(self.NET, "linked")])
        _, startup = await self.ask("/api/bootstrap", "limited")
        self.assertEqual([node["id"] for node in startup["nodes"] if "operator" in node], [])

    async def test_not_logged_in_gets_the_nodes_behind_a_linked_net_with_limited(self):
        # arakasi1/sm-elite#79: the hub reaches 23 nodes, the visitor and the net with 21 behind it.
        self.polls[self.HUB] = {"node": self.HUB, "online": True, "direct": 2, "linked": 23, "conns": [
            self.conn(self.VISITOR, "IN"), self.conn(self.NET, "OUT", ptt=True),
        ]}
        await self.engine._poll_group([self.HUB], set(self.engine.settings.monitored_ids()))
        self.engine.settings.public = "limited"
        socket = await self.client.ws_connect("/ws")
        await socket.send_json({"action": "subscribe", "nodes": [self.HUB]})
        while (message := await socket.receive_json(timeout=5))["type"] != "snapshot":
            pass
        await socket.close()
        self.assertEqual({row["node"]: row.get("linked") for row in message["data"]["conns"]},
                         {self.VISITOR: None, self.NET: 21})
        _, heard = await self.ask(f"/api/heard?nodes={self.HUB}", "limited")
        self.assertEqual([(item["source"], item["linked"]) for item in heard["live"]], [(self.NET, 21)])


class SiteTagTests(SiteApp, AioHTTPTestCase):
    """The site tag (arakasi1/sm-elite#78) names the site that publishes the page: limited sends it to everyone,
    while a partner's operator tag stays trimmed."""

    def settings(self):
        settings = load_settings(HUB_DEMO)
        settings.site_tag = "HDC"
        return settings

    async def test_not_logged_in_gets_the_site_tag_on_our_nodes_with_limited_and_no_operator_tags(self):
        _, limited = await self.ask("/api/bootstrap", "limited")
        _, read = await self.ask("/api/bootstrap", "read")
        tags = {node["id"]: node.get("site_tag") for node in limited["nodes"]}
        self.assertEqual(tags, {node["id"]: node.get("site_tag") for node in read["nodes"]})
        self.assertEqual(tags, {"1993": "HDC", "1994": "HDC", "1995": "HDC", "1990": "HDC", "1991": "HDC",
                                "1992": "HDC", "1996": None, PARTNER_HUB: None})
        self.assertEqual([node["id"] for node in limited["nodes"] if "operator" in node], [])


class SocketCapApp(SiteApp):
    """Live connections through the real app, each arriving from the trusted local proxy for a forwarded-for address."""

    ADDRESS = "203.0.113.5"

    async def get_application(self):
        app = await super().get_application()
        app.router.add_get("/ws", websocket)
        self.sockets = []
        return app

    async def asyncTearDown(self):
        for socket in self.sockets:
            await socket.close()
        await super().asyncTearDown()

    async def connect(self, address=ADDRESS, token=None):
        headers = {"X-Forwarded-For": f"198.51.100.1, {address}"}
        if token:
            headers["Cookie"] = f"smelite={token}"
        socket = await self.client.ws_connect("/ws", headers=headers)
        self.sockets.append(socket)
        return socket

    async def refused(self, address=ADDRESS):
        """The status of a connection the server refuses before the upgrade."""
        with self.assertNoLogs(level="WARNING"):
            with self.assertRaises(WSServerHandshakeError) as caught:
                await self.connect(address)
        return caught.exception.status

    async def fill(self, public, address=ADDRESS):
        self.engine.settings.public = public
        for _ in range(SOCKETS_PER_ADDRESS):
            await self.connect(address)


class LimitedSocketCapTests(SocketCapApp, AioHTTPTestCase):
    async def test_not_logged_in_is_refused_past_the_cap_for_its_forwarded_address(self):
        await self.fill("limited")
        self.assertEqual(await self.refused(), 429)
        # Another address behind the same proxy has its own slots.
        await self.connect("192.0.2.7")

    async def test_closing_a_socket_frees_its_slot(self):
        await self.fill("limited")
        await self.sockets.pop().close()
        # The server frees the slot once its handler sees the close; retry until it has (a round trip each).
        for _ in range(50):
            try:
                await self.connect()
                break
            except WSServerHandshakeError as exc:
                self.assertEqual(exc.status, 429)
        else:
            self.fail("the closed socket's slot was never freed")
        self.assertEqual(await self.refused(), 429)

    async def test_a_logged_in_user_from_the_same_address_is_not_capped(self):
        token = self.log_in("viewer")
        await self.fill("limited")
        for _ in range(SOCKETS_PER_ADDRESS + 1):
            await self.connect(token=token)
        self.assertEqual(await self.refused(), 429)

    async def test_requests_that_never_upgrade_hold_no_slot(self):
        self.engine.settings.public = "limited"
        for _ in range(SOCKETS_PER_ADDRESS + 1):
            response = await self.client.get("/ws", headers={"X-Forwarded-For": self.ADDRESS})
            self.assertEqual(response.status, 400)
        await self.fill("limited")
        self.assertEqual(await self.refused(), 429)

    async def test_read_has_no_cap(self):
        await self.fill("read")
        await self.connect()


class IPv6SocketCapTests(SocketCapApp, AioHTTPTestCase):
    """IPv6 clients count per /64, since a client with a /64 can pick any address in it (arakasi1/sm-elite#64)."""

    def spread(self, count, network="2001:db8:1:2"):
        return [f"{network}::{index + 1:x}" for index in range(count)]

    async def test_addresses_in_one_64_share_the_cap(self):
        self.engine.settings.public = "limited"
        for address in self.spread(SOCKETS_PER_ADDRESS):
            await self.connect(address)
        self.assertEqual(await self.refused("2001:db8:1:2:ffff::99"), 429)

    async def test_each_64_has_its_own_cap(self):
        self.engine.settings.public = "limited"
        for address in self.spread(SOCKETS_PER_ADDRESS):
            await self.connect(address)
        for address in self.spread(SOCKETS_PER_ADDRESS, "2001:db8:1:3"):
            await self.connect(address)
        self.assertEqual(await self.refused("2001:db8:1:3::99"), 429)

    async def test_ipv4_still_counts_per_address(self):
        await self.fill("limited", "203.0.113.5")
        await self.fill("limited", "203.0.113.6")
        self.assertEqual(await self.refused("203.0.113.5"), 429)

    async def test_a_logged_in_user_from_a_full_64_is_not_capped(self):
        token = self.log_in("viewer")
        self.engine.settings.public = "limited"
        for address in self.spread(SOCKETS_PER_ADDRESS):
            await self.connect(address)
        await self.connect("2001:db8:1:2::99", token=token)
        self.assertEqual(await self.refused("2001:db8:1:2::99"), 429)

    async def test_read_has_no_cap(self):
        self.engine.settings.public = "read"
        for address in self.spread(SOCKETS_PER_ADDRESS + 1):
            await self.connect(address)


class NoRolesSocketTests(SocketCapApp, AioHTTPTestCase):
    """The stock demo's nodes with read: no cap, as before."""

    settings = NoRolesSiteTests.settings

    async def test_read_has_no_cap(self):
        await self.fill("read")
        await self.connect()


if __name__ == "__main__":
    unittest.main()
