"""A hub row's last over (fork feature: not since joining), through the HTTP app's live connection.

app_rpt's link timers start when a link joins, so a quiet link reads the same
whether its node talked before it joined or never did. The live view sends,
for each quiet link on a hub, when that node's last over on the hub ended.
"""

import tempfile
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import NodeConfig, Settings, load_settings
from smelite.history import HistoryStore, Keyup
from smelite.monitor import Engine
from smelite.server import forwarded, guard, headers, websocket

HUB_DEMO = Path(__file__).resolve().parent.parent / "config" / "hub-demo" / "smelite.ini"
HUB, EVENT_1, RIDGE = "1993", "1994", "1990"
# The hub demo's made-up outside nodes.
OUTSIDE, MONITOR, VISITOR = "1981", "1982", "1984"


def link(node, since_unkey=-1.0, ptt=False):
    return {"node": node, "desc": "", "state": "ESTABLISHED", "mode": "Transceive", "elapsed": "00:05:00",
            "ptt": ptt, "since_key": 0.0 if ptt else since_unkey, "since_unkey": since_unkey}


class LiveConnectionApp:
    """The real middlewares and live connection, on a scratch data dir with Last heard on. Polls answer from ``answers``."""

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
        self.history = HistoryStore(data / "history.db")
        self.engine = Engine(settings, auth=self.auth, directory=NodeDirectory(data / "astdb.txt", data / "private.txt", "", 15),
                             history=self.history)
        self.answers = {}

        async def answer(node_id):
            return {"node": node_id, "online": True, "rx_keyed": False, "conns": self.answers.get(node_id, [])}

        self.engine._poll_node = answer
        app = web.Application(middlewares=[forwarded, headers, guard])
        app["engine"] = self.engine
        app.router.add_get("/ws", websocket)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.history.close()
        self.auth.close()
        self.tmp.cleanup()

    def heard_before(self, node, source, ended):
        self.history.add(Keyup(node=node, source=source, desc="", started=ended - 4.0, ended=ended))

    async def poll(self, node, *conns):
        self.answers[node] = list(conns)
        await self.engine._poll_group([node], {node})

    async def replay(self, node=HUB, public="read", token=None):
        """Every message a page watching ``node`` gets when it connects, up to the pong."""
        self.engine.settings.public = public
        socket = await self.client.ws_connect("/ws", headers={"Cookie": f"smelite={token}"} if token else {})
        await socket.send_json({"action": "subscribe", "nodes": [node]})
        await socket.send_json({"action": "ping"})
        messages = []
        while (message := await socket.receive_json(timeout=5))["type"] != "pong":
            messages.append(message)
        await socket.close()
        return messages

    async def view(self, **kwargs):
        [view] = [message["data"] for message in await self.replay(**kwargs) if message["type"] == "network_view"]
        return view

    async def last_over(self, **kwargs):
        return (await self.view(**kwargs))["last_over"]


class LastOverTests(LiveConnectionApp, AioHTTPTestCase):
    async def test_a_quiet_link_that_talked_on_the_hub_before_gets_its_last_over(self):
        self.heard_before(HUB, OUTSIDE, 5000.0)
        self.heard_before(HUB, OUTSIDE, 6000.0)
        self.heard_before(HUB, VISITOR, 6100.0)
        # Over on another hub only: this hub has never heard it.
        self.heard_before(EVENT_1, MONITOR, 6200.0)
        await self.poll(HUB, link(OUTSIDE), link(MONITOR), link(VISITOR, since_unkey=30.0), link(RIDGE))
        last_over = await self.last_over()
        # The visitor has talked since it joined, so its row has its own timer; Ridge Hill and the monitor never talked here.
        self.assertEqual(last_over[HUB], {OUTSIDE: 6000.0})

    async def test_an_over_stored_while_running_counts_when_the_link_joins_again(self):
        await self.poll(HUB, link(OUTSIDE))
        self.assertEqual((await self.last_over())[HUB], {})
        await self.poll(HUB, link(OUTSIDE, ptt=True))
        self.engine.keys.open[(HUB, OUTSIDE)].started -= 3
        await self.poll(HUB, link(OUTSIDE, since_unkey=0.0))
        [stored] = self.history.recent([HUB])
        # The link drops and joins again: its timers start over.
        await self.poll(HUB)
        await self.poll(HUB, link(OUTSIDE))
        self.assertEqual((await self.last_over())[HUB], {OUTSIDE: stored["ended"]})

    async def test_a_link_that_left_is_forgotten_and_read_from_last_heard_when_it_joins_again(self):
        await self.poll(HUB, link(OUTSIDE))
        self.assertEqual((await self.last_over())[HUB], {})
        await self.poll(HUB)
        # Stored while the link was gone: only a fresh read from Last heard finds it.
        self.heard_before(HUB, OUTSIDE, 6000.0)
        await self.poll(HUB, link(OUTSIDE))
        self.assertEqual((await self.last_over())[HUB], {OUTSIDE: 6000.0})

    async def test_every_login_role_gets_the_same(self):
        self.heard_before(HUB, OUTSIDE, 6000.0)
        await self.poll(HUB, link(OUTSIDE))
        for role in ("viewer", "operator", "admin"):
            self.auth.create_user(role, "long-password", role)
            token = self.auth.create_session(self.auth.get_user(role))
            self.assertEqual((await self.last_over(token=token))[HUB], {OUTSIDE: 6000.0}, role)

    async def test_with_last_heard_off_nothing_is_known(self):
        self.heard_before(HUB, OUTSIDE, 6000.0)
        self.engine.settings.history_enabled = False
        await self.poll(HUB, link(OUTSIDE))
        self.assertNotIn("last_over", await self.view())


class NoRolesTests(LiveConnectionApp, AioHTTPTestCase):
    """A site with no role keys: no live view, and its snapshots carry nothing new."""

    def settings(self):
        return Settings(nodes=[NodeConfig(node=node, host="demo", port=0, user="demo", password="") for node in ("1998", "1999")])

    async def test_no_live_view_and_the_snapshot_is_unchanged(self):
        self.heard_before("1999", OUTSIDE, 6000.0)
        await self.poll("1999", link(OUTSIDE))
        messages = await self.replay(node="1999")
        self.assertNotIn("network_view", [message["type"] for message in messages])
        [snapshot] = [message["data"] for message in messages if message["type"] == "snapshot"]
        self.assertEqual(set(snapshot["conns"][0]), set(link(OUTSIDE)))
