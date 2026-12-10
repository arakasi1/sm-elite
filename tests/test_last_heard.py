"""Last heard by origin: the API, the live feed and the settings around transmissions."""

import asyncio
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.history import HistoryStore, Keyup
from smelite.monitor import HEARD_PASSES, HEARD_ROW_BUDGET, Engine
from smelite.server import heard

HUB, RIDGE, MESA = "1993", "1990", "1991"
OUTSIDE = "1981"


def network_settings(**kwargs):
    return Settings(demo=True, nodes=[
        NodeConfig(node=HUB, host="hub", port=0, user="demo", password="", label="Hub",
                   network=NodeInfo(role="hub")),
        NodeConfig(node=RIDGE, host="ridge", port=0, user="demo", password="", label="Ridge Hill",
                   network=NodeInfo(role="repeater")),
        NodeConfig(node=MESA, host="mesa", port=0, user="demo", password="", label="Mesa Peak",
                   network=NodeInfo(role="repeater")),
    ], **kwargs)


def stock_settings(**kwargs):
    return Settings(demo=True, nodes=[
        NodeConfig(node=node, host="demo", port=0, user="demo", password="") for node in ("1998", "1999")
    ], **kwargs)


def store(history, node, source, started, ended, desc=""):
    return history.add(Keyup(node=node, source=source, desc=desc, started=started, ended=ended)).id


class HeardCase(AioHTTPTestCase):
    settings = None

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.history = HistoryStore(Path(self.tmp.name) / "history.db")
        self.engine = Engine(self.settings, auth=None, directory=None, history=self.history)
        app = web.Application()
        app["engine"] = self.engine
        app.router.add_get("/api/heard", heard)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.history.close()
        self.tmp.cleanup()

    async def heard(self, query=""):
        response = await self.client.get(f"/api/heard{query}")
        self.assertEqual(response.status, 200)
        return await response.json()


class NetworkHeardApiTests(HeardCase):
    settings = network_settings()

    async def test_returns_one_row_per_transmission_and_keeps_per_node_rows(self):
        origin = store(self.history, RIDGE, "local", 100.2, 104.2, "Local radio")
        store(self.history, HUB, RIDGE, 100.0, 104.1, "Ridge Hill")
        store(self.history, MESA, HUB, 100.1, 104.3, "Hub")
        talker = store(self.history, HUB, OUTSIDE, 200.0, 205.0, "W7TKG Home station")
        store(self.history, RIDGE, HUB, 200.0, 205.0, "Hub")
        store(self.history, MESA, HUB, 200.0, 205.0, "Hub")
        data = await self.heard()
        self.assertTrue(data["enabled"])
        self.assertEqual([item["id"] for item in data["items"]], [talker, origin])
        rf = data["items"][1]
        self.assertEqual((rf["node"], rf["source"], rf["hubs"], rf["kerchunk"]), (RIDGE, "local", [HUB], False))
        self.assertEqual(rf["heard_on"], [RIDGE, HUB, MESA])
        # The echoes are still stored, one row per node, for troubleshooting a link.
        self.assertEqual([row["source"] for row in self.history.recent([HUB])], [OUTSIDE, RIDGE])
        self.assertEqual(len(self.history.recent([HUB, RIDGE, MESA])), 6)

    async def test_a_page_watching_only_the_hub_sees_repeater_rf_at_its_origin(self):
        origin = store(self.history, RIDGE, "local", 100.2, 104.2)
        store(self.history, HUB, RIDGE, 100.0, 104.1)
        data = await self.heard(f"?nodes={HUB}")
        self.assertEqual([item["id"] for item in data["items"]], [origin])

    async def test_kerchunks_are_tagged_and_can_be_left_out(self):
        store(self.history, RIDGE, "local", 100.0, 101.0)
        longer = store(self.history, MESA, "local", 110.0, 113.0)
        data = await self.heard()
        self.assertEqual([item["kerchunk"] for item in data["items"]], [False, True])
        data = await self.heard("?kerchunks=no")
        self.assertEqual([item["id"] for item in data["items"]], [longer])

    async def test_limit_counts_transmissions(self):
        for start in (100.0, 110.0, 120.0):
            store(self.history, RIDGE, "local", start, start + 3)
            store(self.history, HUB, RIDGE, start, start + 3)
            store(self.history, MESA, HUB, start, start + 3)
        data = await self.heard("?limit=2")
        self.assertEqual([item["started"] for item in data["items"]], [120.0, 110.0])

    async def test_limit_is_met_when_its_rows_outnumber_any_one_read(self):
        for start in range(200):
            store(self.history, RIDGE, "local", start * 10.0, start * 10.0 + 3)
            store(self.history, HUB, RIDGE, start * 10.0, start * 10.0 + 3)
            store(self.history, MESA, HUB, start * 10.0, start * 10.0 + 3)
        data = await self.heard("?limit=200")
        self.assertEqual(len(data["items"]), 200)

    async def test_limit_is_met_with_kerchunks_left_out(self):
        longer = [store(self.history, MESA, "local", start, start + 5) for start in (10.0, 20.0)]
        for start in range(30):
            store(self.history, RIDGE, "local", 100.0 + start * 5, 100.0 + start * 5 + 0.5)
        data = await self.heard("?limit=2&kerchunks=no")
        self.assertEqual([item["id"] for item in data["items"]], longer[::-1])

    async def test_a_late_echo_cut_off_by_the_limit_still_finds_its_origin(self):
        for start in (300.0, 310.0):
            store(self.history, RIDGE, "local", start, start + 0.5)
        origin = store(self.history, RIDGE, "local", 100.2, 104.2)
        store(self.history, MESA, HUB, 100.5, 104.5)
        store(self.history, HUB, RIDGE, 100.0, 104.1)
        data = await self.heard("?limit=1&kerchunks=no")
        self.assertEqual([item["id"] for item in data["items"]], [origin])

    async def test_a_busy_node_between_does_not_cut_an_old_echo_from_its_origin(self):
        origins = [store(self.history, RIDGE, "local", start, start + 4) for start in (0.2, 6000.2)]
        for start in (0.0, 6000.0):
            store(self.history, HUB, RIDGE, start, start + 4)
        # Thousands of unrelated key-ups on another repeater in between.
        self.history._db.executemany(
            "INSERT INTO heard (node, source, desc, started, ended) VALUES (?, 'local', '', ?, ?)",
            [(MESA, 10.0 + n, 10.5 + n) for n in range(5200)],
        )
        self.history._db.commit()
        data = await self.heard(f"?nodes={HUB}&limit=2")
        self.assertEqual([item["id"] for item in data["items"]], origins[::-1])

    async def test_a_large_history_is_read_within_the_budget(self):
        # 60,000 stored rows, nearly all kerchunks, asked for with kerchunks hidden: the worst case for reading more.
        rows = []
        for n in range(20000):
            start = n * 5.0
            rows += [(RIDGE, "local", start, start + 0.5), (HUB, RIDGE, start, start + 0.5), (MESA, HUB, start, start + 0.5)]
        self.history._db.executemany("INSERT INTO heard (node, source, desc, started, ended) VALUES (?, ?, '', ?, ?)", rows)
        self.history._db.commit()
        reads = []
        for name in ("recent", "since"):
            method = getattr(self.history, name)

            def counted(*args, method=method, **kwargs):
                found = method(*args, **kwargs)
                reads.append(len(found))
                return found

            setattr(self.history, name, counted)
        started = time.monotonic()
        data = await self.heard("?limit=500&kerchunks=no")
        self.assertEqual(data["items"], [])
        self.assertLessEqual(len(reads), 2 * HEARD_PASSES)
        for passed in range(0, len(reads), 2):
            self.assertLessEqual(sum(reads[passed:passed + 2]), HEARD_ROW_BUDGET)
        self.assertLess(time.monotonic() - started, 5.0)

    async def test_a_hubs_short_key_up_is_not_a_kerchunk(self):
        store(self.history, HUB, "local", 100.0, 101.0)
        data = await self.heard()
        self.assertEqual([item["kerchunk"] for item in data["items"]], [False])

    async def test_live_key_ups_come_back_merged(self):
        await self.engine._record({"node": RIDGE, "online": True, "rx_keyed": True, "conns": []})
        await self.engine._record({"node": HUB, "online": True, "rx_keyed": False, "conns": [
            {"node": RIDGE, "desc": "Ridge Hill", "ptt": True, "since_key": 0.2, "since_unkey": -1},
        ]})
        data = await self.heard(f"?nodes={HUB}")
        [live] = data["live"]
        self.assertEqual((live["node"], live["source"], live["hubs"]), (RIDGE, "local", [HUB]))


class StockHeardApiTests(HeardCase):
    """No roles and unlinked nodes: the same rows as before, short key-ups now kept and tagged."""

    settings = stock_settings()

    async def test_rows_are_the_stored_rows_with_kerchunks_tagged(self):
        store(self.history, "1998", "local", 10.0, 16.0, "Local radio")
        store(self.history, "1998", "27339", 20.0, 26.0, "W2CRA East Coast Reflector")
        store(self.history, "1999", "local", 30.0, 30.3, "Local radio")
        data = await self.heard("?nodes=1998,1999")
        stored = self.history.recent(["1998", "1999"])
        self.assertEqual([{key: item[key] for key in stored[0]} for item in data["items"]], stored)
        self.assertEqual([item["kerchunk"] for item in data["items"]], [True, False, False])
        self.assertEqual([item["hubs"] for item in data["items"]], [[], [], []])

    async def test_a_quiet_node_still_gets_its_own_rows(self):
        for start in range(0, 600, 10):
            store(self.history, "1998", "local", float(start), start + 5.0)
        quiet = store(self.history, "1999", "local", 1.0, 4.0)
        data = await self.heard("?nodes=1999&limit=5")
        self.assertEqual([item["id"] for item in data["items"]], [quiet])


class HeardFeedSocket:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    def heard(self):
        return [item for item in self.sent if item["type"] == "heard"]


class HeardFeedTests(unittest.IsolatedAsyncioTestCase):
    """The websocket live feed sends transmissions to every page that heard them."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.history = HistoryStore(Path(self.tmp.name) / "history.db")
        self.engine = Engine(network_settings(), auth=None, directory=None, history=self.history)
        self.hub_page = HeardFeedSocket()
        self.mesa_page = HeardFeedSocket()
        for socket, node in ((self.hub_page, HUB), (self.mesa_page, MESA)):
            self.engine.hub.add(socket)
            self.engine.hub.subscribe(socket, {node})

    async def asyncTearDown(self):
        self.history.close()
        self.tmp.cleanup()

    async def poll(self, node, rx=False, links=()):
        conns = [{"node": source, "desc": "", "ptt": keyed, "since_key": 0.0 if keyed else 1.0,
                  "since_unkey": -1 if keyed else 0.0} for source, keyed in links]
        await self.engine._record({"node": node, "online": True, "rx_keyed": rx, "conns": conns})

    async def test_repeater_rf_reaches_a_page_watching_only_the_hub(self):
        await self.poll(RIDGE, rx=True, links=[(HUB, False)])
        await self.poll(HUB, links=[(RIDGE, True), (MESA, False)])
        live = self.hub_page.heard()[-1]["live"]
        self.assertEqual([(item["node"], item["source"]) for item in live], [(RIDGE, "local")])
        # Mesa Peak isn't hearing it yet, so its page has nothing live.
        self.assertTrue(all(not message["live"] for message in self.mesa_page.heard()))

        self.engine.keys.open[(RIDGE, "local")].started -= 3
        await self.poll(RIDGE, links=[(HUB, False)])
        [done] = self.hub_page.heard()[-1]["done"]
        self.assertEqual((done["node"], done["hubs"], done["kerchunk"]), (RIDGE, [HUB], False))
        self.assertEqual(self.hub_page.heard()[-1]["live"], [])
        # The hub's echo ending later sends no second row.
        sent = len(self.hub_page.heard())
        await self.poll(HUB, links=[(RIDGE, False), (MESA, False)])
        self.assertTrue(all(not message["done"] for message in self.hub_page.heard()[sent:]))

    async def test_a_page_joining_later_gets_live_transmissions(self):
        await self.poll(RIDGE, rx=True)
        await self.poll(HUB, links=[(RIDGE, True)])
        late = HeardFeedSocket()
        self.engine.hub.add(late)
        self.engine.hub.subscribe(late, {HUB})
        await self.engine.hub.replay(late)
        [message] = late.heard()
        self.assertEqual([item["node"] for item in message["live"]], [RIDGE])

    async def test_stock_node_feed_still_reaches_its_page(self):
        engine = Engine(stock_settings(), auth=None, directory=None, history=self.history)
        page = HeardFeedSocket()
        engine.hub.add(page)
        engine.hub.subscribe(page, {"1999"})
        await engine._record({"node": "1998", "online": True, "rx_keyed": True, "conns": []})
        self.assertEqual(page.heard(), [])
        await engine._record({"node": "1999", "online": True, "rx_keyed": True, "conns": []})
        [message] = page.heard()
        self.assertEqual([(item["node"], item["source"]) for item in message["live"]], [("1999", "local")])
        await engine._record({"node": "1999", "online": True, "rx_keyed": False, "conns": []})
        done = page.heard()[-1]["done"]
        self.assertEqual([(item["node"], item["kerchunk"]) for item in done], [("1999", True)])


class SettingsTests(unittest.TestCase):
    def load(self, history):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text(textwrap.dedent(f"""\
                [server]
                demo = yes
                [history]
                {history}
                """))
            return load_settings(path)

    def test_kerchunk_threshold_defaults_to_one_and_a_half_seconds(self):
        self.assertEqual(self.load("enabled = yes").kerchunk_seconds, 1.5)

    def test_kerchunk_threshold_is_read_from_history(self):
        self.assertEqual(self.load("kerchunk_seconds = 2").kerchunk_seconds, 2.0)

    def test_engine_uses_the_threshold(self):
        history = HistoryStore(Path(tempfile.mkdtemp()) / "history.db")
        try:
            store(history, "1998", "local", 10.0, 12.0)
            engine = Engine(stock_settings(kerchunk_seconds=2.5), auth=None, directory=None, history=history)
            [item] = engine.heard(["1998"], 50)["items"]
            self.assertTrue(item["kerchunk"])
        finally:
            history.close()


class RepeaterPollTests(unittest.TestCase):
    def test_repeaters_poll_at_the_floor_whatever_their_interval(self):
        settings = network_settings()
        for node in settings.nodes:
            node.poll_interval = 1.0
        engine = Engine(settings, auth=None, directory=None)
        self.assertEqual(engine._poll_interval({HUB}), 1.0)
        self.assertEqual(engine._poll_interval({HUB, RIDGE}), 0.4)

    def test_without_roles_the_interval_is_as_configured(self):
        settings = stock_settings()
        settings.nodes[0].poll_interval = 0.7
        engine = Engine(settings, auth=None, directory=None)
        self.assertEqual(engine._poll_interval({"1998", "1999"}), 0.7)
        self.assertEqual(engine._poll_interval({"1999"}), 1.0)


if __name__ == "__main__":
    unittest.main()
