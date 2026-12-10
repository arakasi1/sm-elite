"""Repeater strip and hub cards: who each hub carries now, and which repeaters need their full card."""

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace

from smelite import server
from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.monitor import Engine
from smelite.network import NetworkTracker

HUB_DEMO = Path(__file__).resolve().parents[1] / "config" / "hub-demo" / "smelite.ini"

HUB, EVENT_1, EVENT_2 = "1993", "1994", "1995"
RIDGE, MESA, PARTNER = "1990", "1991", "1996"
OUTSIDE, APP, PARTNER_HOME = "1981", "N0APP", "1985"

ROLES = {
    HUB: NodeInfo(label="Hub", role="hub"),
    EVENT_1: NodeInfo(label="Event 1", role="hub"),
    EVENT_2: NodeInfo(label="Event 2", role="hub"),
    RIDGE: NodeInfo(label="Ridge Hill", role="repeater"),
    MESA: NodeInfo(label="Mesa Peak", role="repeater"),
    PARTNER: NodeInfo(label="Valley", role="repeater", operator="VRA", exclusive=False),
}


def link(node, ptt=False, state="ESTABLISHED", desc=""):
    return {"node": node, "state": state, "ptt": ptt, "desc": desc}


def snap(node, *conns, rx=False, online=True):
    return {
        "node": node,
        "online": online,
        "rx_keyed": rx,
        "conns": [conn if isinstance(conn, dict) else link(conn) for conn in conns] if online else [],
    }


class OnAirTests(unittest.TestCase):
    def setUp(self):
        self.tracker = NetworkTracker(ROLES)

    def feed(self, *snapshots, now=100.0):
        for snapshot in snapshots:
            self.tracker.observe(snapshot, now)

    def test_rf_key_up_on_a_repeater_is_that_repeaters_rf_not_its_echoes(self):
        self.feed(
            snap(HUB, link(RIDGE, ptt=True), MESA),
            snap(RIDGE, HUB, rx=True),
            # The hub relays Ridge Hill's audio to Mesa Peak: an echo, not a talker.
            snap(MESA, link(HUB, ptt=True)),
        )
        self.assertEqual(self.tracker.on_air(HUB, 100.0), [{"node": RIDGE, "kind": "rf", "desc": ""}])

    def test_outside_talker_on_the_hub_is_named_with_its_description(self):
        self.feed(
            snap(HUB, RIDGE, link(OUTSIDE, ptt=True, desc="N0OUT Home station")),
            snap(RIDGE, link(HUB, ptt=True)),
        )
        self.assertEqual(self.tracker.on_air(HUB, 100.0),
                         [{"node": OUTSIDE, "kind": "link", "desc": "N0OUT Home station"}])

    def test_two_talkers_at_once_are_two_origins(self):
        self.feed(
            snap(HUB, link(RIDGE, ptt=True), link(MESA, ptt=True)),
            snap(RIDGE, link(HUB, ptt=True), rx=True),
            snap(MESA, link(HUB, ptt=True), rx=True),
        )
        self.assertEqual([item["node"] for item in self.tracker.on_air(HUB, 100.0)], [RIDGE, MESA])

    def test_a_quiet_hub_has_nobody_on_the_air(self):
        self.feed(snap(HUB, RIDGE, OUTSIDE), snap(RIDGE, HUB))
        self.assertEqual(self.tracker.on_air(HUB, 100.0), [])

    def test_a_repeater_keyed_with_no_source_yet_is_named_itself(self):
        # Its own poll has not caught the key-up yet.
        self.feed(snap(HUB, link(RIDGE, ptt=True)), snap(RIDGE, HUB))
        self.assertEqual(self.tracker.on_air(HUB, 100.0), [{"node": RIDGE, "kind": "link", "desc": ""}])

    def test_audio_through_a_repeater_in_two_hubs_comes_from_the_other_hubs_talker(self):
        self.feed(
            snap(HUB, link(PARTNER, ptt=True)),
            # The partner hears Event 2 and passes it on to the hub (nothing comes back from the hub).
            snap(PARTNER, link(EVENT_2, ptt=True), HUB),
            snap(EVENT_2, PARTNER, link(OUTSIDE, ptt=True, desc="N0OUT")),
        )
        self.assertEqual(self.tracker.on_air(HUB, 100.0), [{"node": OUTSIDE, "kind": "link", "desc": "N0OUT"}])
        self.assertEqual(self.tracker.on_air(EVENT_2, 100.0), [{"node": OUTSIDE, "kind": "link", "desc": "N0OUT"}])

    def test_an_offline_or_stale_hub_has_nobody_on_the_air(self):
        self.feed(snap(EVENT_1, online=False), snap(HUB, link(OUTSIDE, ptt=True)), now=100.0)
        self.assertEqual(self.tracker.on_air(EVENT_1, 100.0), [])
        self.assertEqual(self.tracker.on_air(HUB, 200.0), [])
        self.assertEqual(self.tracker.on_air(EVENT_2, 100.0), [])



class FullCardTests(unittest.TestCase):
    """A repeater's full card shows only while something about it is out of the ordinary."""

    def setUp(self):
        self.tracker = NetworkTracker(ROLES)

    def feed(self, *snapshots, now=100.0):
        for snapshot in snapshots:
            self.tracker.observe(snapshot, now)

    def test_a_repeater_sitting_in_one_hub_needs_no_card(self):
        self.feed(snap(HUB, RIDGE), snap(RIDGE, HUB))
        self.assertFalse(self.tracker.needs_card(RIDGE, 100.0))

    def test_a_repeater_in_no_hub_needs_its_card(self):
        self.feed(snap(HUB), snap(RIDGE))
        self.assertTrue(self.tracker.needs_card(RIDGE, 100.0))

    def test_an_extra_link_beside_the_hub_needs_its_card(self):
        self.feed(snap(RIDGE, HUB, OUTSIDE))
        self.assertTrue(self.tracker.needs_card(RIDGE, 100.0))

    def test_a_link_still_connecting_needs_its_card(self):
        self.feed(snap(RIDGE, HUB, link(EVENT_1, state="CONNECTING")))
        self.assertTrue(self.tracker.needs_card(RIDGE, 100.0))

    def test_two_hubs_need_the_card_unless_the_repeater_is_not_exclusive(self):
        self.feed(snap(RIDGE, HUB, EVENT_1), snap(PARTNER, HUB, EVENT_2))
        self.assertTrue(self.tracker.needs_card(RIDGE, 100.0))
        self.assertFalse(self.tracker.needs_card(PARTNER, 100.0))

    def test_a_repeater_that_cannot_be_read_needs_its_card_for_the_error(self):
        # The hubs still place it, but only its card says what went wrong.
        self.feed(snap(HUB, RIDGE), snap(EVENT_1), snap(EVENT_2), snap(RIDGE, online=False))
        self.assertEqual(self.tracker.hubs_of(RIDGE), [HUB])
        self.assertTrue(self.tracker.needs_card(RIDGE, 100.0))

    def test_a_repeater_not_polled_yet_shows_no_card_until_its_poll_says_why(self):
        # Polling stops while nobody watches; when a page opens, the hub's poll can come
        # before the repeaters'. Their old snapshots must not flash every full card.
        self.assertFalse(self.tracker.needs_card(RIDGE, 100.0))
        self.feed(snap(HUB, RIDGE), snap(RIDGE, HUB), snap(MESA), now=100.0)
        self.feed(snap(HUB, RIDGE), now=200.0)
        self.assertEqual(self.tracker.live_view(200.0)["cards"], [])
        self.feed(snap(MESA), now=200.5)
        self.assertEqual(self.tracker.live_view(200.5)["cards"], [MESA])


class LiveViewTests(unittest.TestCase):
    """The ``network_view`` message body: every hub's talkers and the repeaters that need a card."""

    def test_view_covers_every_hub_and_lists_cards_in_config_order(self):
        tracker = NetworkTracker(ROLES)
        for snapshot in (
            snap(HUB, link(RIDGE, ptt=True), MESA),
            snap(RIDGE, HUB, rx=True),
            snap(MESA, link(HUB, ptt=True)),
            snap(PARTNER, HUB, PARTNER_HOME),
        ):
            tracker.observe(snapshot, 100.0)
        self.assertEqual(tracker.live_view(100.0), {
            "on_air": {HUB: [{"node": RIDGE, "kind": "rf", "desc": ""}], EVENT_1: [], EVENT_2: []},
            "cards": [PARTNER],
        })

    def test_a_partner_repeater_in_its_own_hub_needs_no_card_and_is_heard_through_the_join(self):
        partner_hub = "1997"
        tracker = NetworkTracker({**ROLES, partner_hub: NodeInfo(label="Valley Hub", role="hub", operator="VRA")})
        for snapshot in (
            snap(HUB, RIDGE, link(partner_hub, ptt=True)),
            snap(RIDGE, HUB),
            snap(partner_hub, HUB, link(PARTNER, ptt=True)),
            snap(PARTNER, partner_hub, rx=True),
        ):
            tracker.observe(snapshot, 100.0)
        # It is in the partner hub only; the club hub carries it through the hubs' link.
        self.assertEqual(tracker.hubs_of(PARTNER), [partner_hub])
        self.assertEqual(tracker.live_view(100.0)["cards"], [])
        self.assertEqual(tracker.on_air(HUB, 100.0), [{"node": PARTNER, "kind": "rf", "desc": ""}])

    def test_without_roles_the_view_is_empty(self):
        tracker = NetworkTracker({"1998": NodeInfo(label="Demo repeater"), "1999": NodeInfo()})
        tracker.observe(snap("1998", link("1999", ptt=True)), 100.0)
        self.assertEqual(tracker.live_view(100.0), {"on_air": {}, "cards": []})


class PageAssetsTests(unittest.TestCase):
    def test_the_strip_files_load_before_app_js_with_a_cache_stamp(self):
        request = SimpleNamespace(app={"engine": SimpleNamespace(settings=Settings())})
        html = server.index(request).text
        script = html.index('"js/network.js?v=')
        self.assertLess(script, html.index('"js/app.js?v='))
        self.assertIn('"css/network.css?v=', html)


class Socket:
    """Websocket stand-in that keeps every message."""

    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    def of(self, kind):
        return [item for item in self.sent if item["type"] == kind]


class EngineLiveViewTests(unittest.IsolatedAsyncioTestCase):
    """The engine sends the live view to every page when it changes, and replays it."""

    async def run_until(self, engine, done, timeout=3.0):
        task = asyncio.create_task(engine._poll_loop())
        try:
            deadline = asyncio.get_running_loop().time() + timeout
            while not done():
                self.assertLess(asyncio.get_running_loop().time(), deadline, "timed out")
                await asyncio.sleep(0.05)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_hub_demo_sends_the_live_view_to_a_page_watching_only_the_hub(self):
        engine = Engine(load_settings(HUB_DEMO), auth=None, directory=None)
        socket = Socket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, {"1993"})

        def complete():
            # The view is published per poll, so wait for one computed once the
            # partner repeater is known to sit in its own hub, not just for every snapshot.
            views = socket.of("network_view")
            return (views and set(engine.network.nodes()) <= set(engine.hub.snapshots)
                    and engine.network.hubs_of("1996") == ["1997"])

        await self.run_until(engine, complete)
        view = socket.of("network_view")[-1]["data"]
        self.assertEqual(list(view["on_air"]), ["1993", "1994", "1995", "1997"])
        # The partner repeater sits plainly in the partner's hub, so its tile says it all.
        self.assertNotIn("1996", view["cards"])
        self.assertNotIn("1990", view["cards"])
        # Sent on change only: never the same view twice in a row.
        views = [item["data"] for item in socket.of("network_view")]
        self.assertTrue(all(a != b for a, b in zip(views, views[1:])))

        late = Socket()
        engine.hub.add(late)
        engine.hub.subscribe(late, {"1990"})
        await engine.hub.replay(late)
        self.assertEqual(late.of("network_view")[-1]["data"], engine.hub.network_view)

    async def test_stock_demo_sends_no_live_view(self):
        nodes = [NodeConfig(node=node, host="demo", port=0, user="demo", password="", label="Demo")
                 for node in ("1998", "1999")]
        engine = Engine(Settings(demo=True, nodes=nodes), auth=None, directory=None)
        socket = Socket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, {"1998"})
        await self.run_until(engine, lambda: len(socket.of("snapshot")) >= 2)
        await engine.hub.replay(socket)
        self.assertEqual(socket.of("network_view"), [])

if __name__ == "__main__":
    unittest.main()
