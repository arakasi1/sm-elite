"""Repeater tile figures (arakasi1/sm-elite#68): each repeater's On air time, through the HTTP app.

On air is the repeater's air time (``tx_seconds``, app_rpt's ``TxTimeToday``), the
figure the Stats page calls Air time. It reaches the tiles with today's other
counters, in the startup data and the socket's ``today`` messages.
"""

import tempfile
import time
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.airtime import TxCounters
from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import NodeConfig, load_settings
from smelite.monitor import Engine
from smelite.server import bootstrap, forwarded, guard, headers, websocket
from smelite.totals import TotalsStore

HUB_DEMO = Path(__file__).resolve().parent.parent / "config" / "hub-demo" / "smelite.ini"
STOCK = Path(__file__).resolve().parent.parent / "config" / "smelite.ini"
RIDGE, MESA, CANYON, HUB = "1990", "1991", "1992", "1993"


class TotalsApp:
    """The real middlewares and handlers on a real site (not demo mode) with daily totals, startup data and socket."""

    WATCH = RIDGE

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
        self.auth.close()
        self.tmp.cleanup()

    def log_in(self, role):
        self.auth.create_user(role, "long-password", role)
        return self.auth.create_session(self.auth.get_user(role))

    async def air(self, node, *readings):
        """app_rpt readings of ``TxTimeToday``, five seconds apart up to now, saved as the minute's flush saves them.

        A node's first reading is only a starting point; each later one adds its change.
        """
        now = time.time()
        for index, seconds in enumerate(readings):
            self.engine.daily.observe_air(node, TxCounters(seconds, seconds), now - 5 * (len(readings) - 1 - index))
        await self.engine._flush_totals(force=True)

    async def startup(self, public, token=None):
        self.engine.settings.public = public
        response = await self.client.get("/api/bootstrap", headers={"Cookie": f"smelite={token}"} if token else {})
        self.assertEqual(response.status, 200)
        return await response.json()

    async def open(self, public, token=None):
        """A subscribed socket and every message of its replay. The replay is sent before the pong."""
        self.engine.settings.public = public
        socket = await self.client.ws_connect("/ws", headers={"Cookie": f"smelite={token}"} if token else {})
        await socket.send_json({"action": "subscribe", "nodes": [self.WATCH]})
        await socket.send_json({"action": "ping"})
        return socket, await self.until(socket, "pong")

    async def until(self, socket, kind):
        messages = []
        while True:
            message = await socket.receive_json(timeout=5)
            messages.append(message)
            if message["type"] == kind:
                return messages


def on_air(messages):
    """Each repeater's On air seconds in the last today message."""
    today = [message["data"] for message in messages if message["type"] == "today"][-1]
    return {node: today["nodes"][node]["tx_seconds"] for node in (RIDGE, MESA, CANYON)}


class OnAirTests(TotalsApp, AioHTTPTestCase):
    """The hub demo's repeaters: On air for each, in the startup data, on connect and as it grows."""

    async def test_startup_data_carries_each_repeaters_on_air_time(self):
        await self.air(RIDGE, 600.0, 642.5)
        await self.air(MESA, 60.0, 63.0)
        startup = await self.startup("read")
        figures = startup["today"]["nodes"]
        self.assertEqual({node: figures[node]["tx_seconds"] for node in (RIDGE, MESA, CANYON)},
                         {RIDGE: 42.5, MESA: 3.0, CANYON: 0})
        # Heard (the receiver's talk time) and the rest of the tile's figures come with it.
        self.assertEqual({key: figures[RIDGE][key] for key in ("keyups", "kerchunks", "talk_seconds")},
                         {"keyups": 0, "kerchunks": 0, "talk_seconds": 0})

    async def test_the_socket_sends_on_air_on_connect_and_when_it_grows(self):
        await self.air(RIDGE, 600.0, 642.5)
        socket, replayed = await self.open("read")
        self.assertEqual(on_air(replayed)[RIDGE], 42.5)
        await self.air(RIDGE, 652.5)
        self.assertEqual(on_air(await self.until(socket, "today")), {RIDGE: 52.5, MESA: 0, CANYON: 0})
        await socket.close()

    async def test_logged_in_users_get_the_same_figures(self):
        await self.air(RIDGE, 600.0, 642.5)
        for role in ("viewer", "operator"):
            token = self.log_in(role)
            self.assertEqual((await self.startup("read", token))["today"]["nodes"][RIDGE]["tx_seconds"], 42.5, role)
            socket, replayed = await self.open("read", token)
            self.assertEqual(on_air(replayed)[RIDGE], 42.5, role)
            await socket.close()


    async def test_with_public_none_only_logged_in_users_get_the_figures(self):
        await self.air(RIDGE, 600.0, 642.5)
        # The login screen still reads the startup data; the figures are the network's activity.
        self.assertNotIn("today", await self.startup("none"))
        self.assertEqual((await self.startup("none", self.log_in("viewer")))["today"]["nodes"][RIDGE]["tx_seconds"], 42.5)

    async def test_a_public_value_it_doesnt_know_keeps_the_figures_from_someone_not_logged_in(self):
        # Fails closed: a later public value gets the figures only once it is added on purpose.
        await self.air(RIDGE, 600.0, 642.5)
        self.assertNotIn("today", await self.startup("members"))
        self.assertIn("today", await self.startup("members", self.log_in("viewer")))


class NoRolesTests(TotalsApp, AioHTTPTestCase):
    """A site with no role keys (the stock demo's nodes) has no tiles: no counters in the startup data or on the socket."""

    WATCH = "1998"

    def settings(self):
        settings = load_settings(STOCK)
        settings.nodes = [
            NodeConfig(node="1998", host="demo", port=0, user="demo", password="", voters=["1998"], label="Demo repeater"),
            NodeConfig(node="1999", host="demo", port=0, user="demo", password="", label="Second demo"),
        ]
        return settings

    async def test_no_counters_in_the_startup_data_or_on_the_socket(self):
        self.engine.daily.observe_tx({"node": "1998", "online": True, "tx_keyed": True}, time.time() - 2)
        self.engine.daily.observe_tx({"node": "1998", "online": True, "tx_keyed": True}, time.time())
        await self.engine._flush_totals(force=True)
        for public in ("read", "limited"):
            self.assertNotIn("today", await self.startup(public), public)
            socket, replayed = await self.open(public)
            self.assertEqual([message for message in replayed if message["type"] == "today"], [], public)
            await socket.close()


if __name__ == "__main__":
    unittest.main()
