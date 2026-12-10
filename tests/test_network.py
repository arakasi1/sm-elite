"""Network tracker: which hubs each repeater is in, read from the nodes' live links."""

import asyncio
import unittest
from pathlib import Path

from smelite.config import NodeConfig, NodeInfo, Settings, load_settings
from smelite.monitor import Engine
from smelite.network import NetworkTracker

HUB_DEMO = Path(__file__).resolve().parents[1] / "config" / "hub-demo" / "smelite.ini"

HUB, EVENT_1, EVENT_2 = "1993", "1994", "1995"
# The partner sorts before the others, so config order differs from numeric order.
RIDGE, MESA, PARTNER = "1990", "1991", "1989"
OUTSIDE = "1981"

ROLES = {
    HUB: NodeInfo(label="Hub", role="hub"),
    EVENT_1: NodeInfo(label="Event 1", role="hub"),
    EVENT_2: NodeInfo(label="Event 2", role="hub"),
    RIDGE: NodeInfo(label="Ridge Hill", role="repeater"),
    MESA: NodeInfo(label="Mesa Peak", role="repeater"),
    PARTNER: NodeInfo(label="Partner", role="repeater", operator="PTR", exclusive=False),
}


def snap(node, *links, online=True, state="ESTABLISHED"):
    return {
        "node": node,
        "online": online,
        "conns": [{"node": other, "state": state} for other in links] if online else [],
    }


class HubMembershipTests(unittest.TestCase):
    def setUp(self):
        self.tracker = NetworkTracker(ROLES)

    def feed(self, *snapshots, now=100.0):
        changed = False
        for snapshot in snapshots:
            changed = self.tracker.observe(snapshot, now) or changed
        return changed

    def test_repeater_linked_to_the_hub_is_in_the_hub(self):
        self.feed(snap(HUB, RIDGE, OUTSIDE), snap(RIDGE, HUB))
        self.assertEqual(self.tracker.hubs_of(RIDGE), [HUB])
        self.assertEqual(self.tracker.repeaters_in(HUB), [RIDGE])

    def test_moved_to_event_1_it_is_in_event_1(self):
        self.feed(snap(HUB, RIDGE), snap(EVENT_1), snap(RIDGE, HUB), now=100.0)
        self.assertTrue(self.feed(snap(HUB), snap(EVENT_1, RIDGE), snap(RIDGE, EVENT_1), now=101.0))
        self.assertEqual(self.tracker.hubs_of(RIDGE), [EVENT_1])
        self.assertEqual(self.tracker.repeaters_in(HUB), [])
        self.assertEqual(self.tracker.repeaters_in(EVENT_1), [RIDGE])

    def test_with_no_hub_link_it_is_in_no_hub(self):
        # A link to an outside node is not a hub.
        self.feed(snap(HUB, OUTSIDE), snap(RIDGE, OUTSIDE))
        self.assertEqual(self.tracker.hubs_of(RIDGE), [])

    def test_links_to_two_hubs_are_both_reported_in_config_order(self):
        self.feed(snap(MESA, EVENT_1, HUB))
        self.assertEqual(self.tracker.hubs_of(MESA), [HUB, EVENT_1])
        self.assertTrue(self.tracker.payload()["repeaters"][MESA]["exclusive"])

    def test_a_link_still_connecting_does_not_count(self):
        self.feed(snap(RIDGE, HUB, state="CONNECTING"))
        self.assertEqual(self.tracker.hubs_of(RIDGE), [])

    def test_a_repeater_that_cannot_be_read_is_placed_by_the_hubs(self):
        self.feed(snap(HUB, RIDGE), snap(EVENT_1), snap(EVENT_2), snap(RIDGE, online=False))
        self.assertEqual(self.tracker.hubs_of(RIDGE), [HUB])

    def test_nothing_known_is_unknown_not_empty(self):
        self.assertIsNone(self.tracker.hubs_of(RIDGE))
        self.feed(snap(RIDGE, online=False), snap(HUB, online=False))
        self.assertIsNone(self.tracker.hubs_of(RIDGE))

    def test_stale_snapshots_are_ignored(self):
        self.feed(snap(RIDGE, HUB), now=100.0)
        self.feed(snap(MESA), now=200.0)
        self.assertIsNone(self.tracker.hubs_of(RIDGE))

    def test_observe_reports_changes_only(self):
        self.assertTrue(self.feed(snap(RIDGE, HUB), now=100.0))
        self.assertFalse(self.feed(snap(RIDGE, HUB), now=101.0))
        self.assertTrue(self.feed(snap(RIDGE), now=102.0))

    def test_partner_in_several_hubs_on_purpose(self):
        self.feed(snap(PARTNER, HUB, EVENT_2, OUTSIDE))
        self.assertEqual(self.tracker.hubs_of(PARTNER), [HUB, EVENT_2])
        self.assertFalse(self.tracker.payload()["repeaters"][PARTNER]["exclusive"])

    def test_payload_lists_every_repeater_in_config_order(self):
        self.feed(snap(HUB, RIDGE), snap(RIDGE, HUB), snap(MESA))
        self.assertEqual(self.tracker.payload(), {
            "hubs": [HUB, EVENT_1, EVENT_2],
            "repeaters": {
                RIDGE: {"hubs": [HUB], "exclusive": True},
                MESA: {"hubs": [], "exclusive": True},
                PARTNER: {"hubs": None, "exclusive": False},
            },
        })
        self.assertEqual(list(self.tracker.payload()["repeaters"]), [RIDGE, MESA, PARTNER])

    def test_without_roles_it_tracks_nothing(self):
        tracker = NetworkTracker({"1998": NodeInfo(label="Demo repeater"), "1999": NodeInfo()})
        self.assertFalse(tracker.active)
        self.assertFalse(tracker.observe(snap("1998", "1999"), 100.0))
        self.assertEqual(tracker.payload(), {"hubs": [], "repeaters": {}})


class NetworkSocket:
    """Websocket stand-in that keeps every message."""

    def __init__(self):
        self.sent = []
        self.arrived = asyncio.Event()

    async def send_json(self, payload):
        self.sent.append(payload)
        self.arrived.set()

    def of(self, kind):
        return [item for item in self.sent if item["type"] == kind]


class EngineNetworkTests(unittest.IsolatedAsyncioTestCase):
    """The engine feeds the tracker and sends hub membership to every page."""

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

    async def test_hub_demo_sends_membership_to_a_page_watching_only_the_hub(self):
        # Last heard off, so only watched nodes would be polled without roles.
        engine = Engine(load_settings(HUB_DEMO), auth=None, directory=None)
        self.assertTrue(engine.network.active)
        socket = NetworkSocket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, {"1993"})

        def placed():
            messages = socket.of("network")
            return messages and messages[-1]["data"]["repeaters"]["1990"]["hubs"] == ["1993"]

        # Every hub and repeater gets polled, not only the watched hub.
        await self.run_until(engine, lambda: placed() and set(engine.network.nodes()) <= set(engine.hub.snapshots))
        last = socket.of("network")[-1]["data"]
        self.assertEqual(last["hubs"], ["1993", "1994", "1995", "1997"])
        self.assertEqual(list(last["repeaters"]), ["1990", "1991", "1992", "1996"])
        # Snapshots still go only to the page that watches the node.
        self.assertEqual({item["data"]["node"] for item in socket.of("snapshot")}, {"1993"})

        # A page that joins later gets the current membership straight away.
        late = NetworkSocket()
        engine.hub.add(late)
        engine.hub.subscribe(late, {"1990"})
        await engine.hub.replay(late)
        self.assertEqual(late.of("network")[-1]["data"], engine.network.payload())

    async def test_stock_demo_sends_no_network_message_and_polls_as_before(self):
        nodes = [NodeConfig(node=node, host="demo", port=0, user="demo", password="", label="Demo")
                 for node in ("1998", "1999")]
        engine = Engine(Settings(demo=True, nodes=nodes), auth=None, directory=None)
        self.assertFalse(engine.network.active)
        socket = NetworkSocket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, {"1998"})
        await self.run_until(engine, lambda: len(socket.of("snapshot")) >= 2)
        self.assertEqual(socket.of("network"), [])
        self.assertNotIn("1999", engine.hub.snapshots)
        await engine.hub.replay(socket)
        self.assertEqual(socket.of("network"), [])


if __name__ == "__main__":
    unittest.main()
