"""Manager verbs (fork feature): Move, Add, Remove, Disconnect and Undo on a hub network."""

import asyncio
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite import demo, demo_network
from smelite.actions import ActionLog
from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import NodeConfig, NodeInfo, Settings
from smelite.demo_network import LiveLinks
from smelite.monitor import Engine
from smelite.server import VERB_ROUTES, guard

HUB, EVENT_1, EVENT_2 = "1993", "1994", "1995"
RIDGE, MESA, CANYON, PARTNER = "1990", "1991", "1992", "1996"
PARTNER_HUB, PARTNER_STATION = "1997", "1985"
OUTSIDE, MONITOR = "1981", "1982"
T0 = 1_800_000_000.0


def conns(node, links, now=T0):
    return {conn["node"]: conn for conn in demo.snapshot(node, now, links=links)["conns"]}


class DemoLinkCommandTests(unittest.TestCase):
    """The hub demo's simulator applies the link commands its nodes accept."""

    def setUp(self):
        self.links = LiveLinks(connect_seconds=0)

    def send(self, command, local, now=T0):
        return demo.command_result(command, local, self.links, now=now)

    def test_a_hub_dials_a_repeater_and_both_sides_see_the_link(self):
        self.assertTrue(self.send(f"rpt cmd {EVENT_1} ilink 13 {CANYON}", EVENT_1).startswith("OK"))
        self.assertEqual(conns(EVENT_1, self.links)[CANYON]["direction"], "OUT")
        self.assertEqual(conns(CANYON, self.links)[EVENT_1]["state"], "ESTABLISHED")

    def test_a_drop_removes_the_link_whichever_side_dialed(self):
        self.send(f"rpt cmd {HUB} ilink 11 {CANYON}", HUB)
        self.assertNotIn(CANYON, conns(HUB, self.links))
        self.assertNotIn(HUB, conns(CANYON, self.links))

    def test_a_new_link_is_connecting_for_a_moment(self):
        links = LiveLinks(connect_seconds=1.0)
        demo.command_result(f"rpt cmd {EVENT_1} ilink 13 {CANYON}", EVENT_1, links, now=T0)
        self.assertEqual(conns(EVENT_1, links, T0 + 0.5)[CANYON]["state"], "CONNECTING")
        self.assertEqual(conns(EVENT_1, links, T0 + 1.5)[CANYON]["state"], "ESTABLISHED")

    def test_monitor_links_keep_their_mode(self):
        self.send(f"rpt cmd {EVENT_2} ilink 12 {OUTSIDE}", EVENT_2)
        self.assertEqual(conns(EVENT_2, self.links)[OUTSIDE]["mode"], "Monitor")

    def test_a_dropped_part_time_link_stays_dropped(self):
        self.send(f"rpt cmd {HUB} ilink 11 {PARTNER}", HUB)
        for offset in range(0, 180, 30):
            self.assertNotIn(PARTNER, conns(HUB, self.links, T0 - T0 % 180 + offset))

    def test_read_only_repeaters_refuse_and_change_nothing(self):
        result = self.send(f"rpt cmd {RIDGE} ilink 11 {HUB}", RIDGE)
        self.assertEqual(result, demo_network.REFUSED)
        self.assertIn(HUB, conns(RIDGE, self.links))

    def test_each_simulator_has_its_own_links(self):
        self.send(f"rpt cmd {HUB} ilink 11 {CANYON}", HUB)
        self.assertIn(CANYON, conns(HUB, LiveLinks()))
        self.assertIn(CANYON, [conn["node"] for conn in demo.snapshot(HUB, T0)["conns"]])


def node(number, role="", label="", control="hub", exclusive=True, operator="", **extra):
    return NodeConfig(node=number, host="demo", port=0, user="demo", password="", label=label,
                      network=NodeInfo(role=role, control=control, exclusive=exclusive, operator=operator), **extra)


def network(control="hub", exclusive=True, partner_exclusive=True):
    """The hub demo's nodes, each with its own login, and the repeaters' control mode."""
    return [
        node(HUB, "hub", "Hub"),
        node(EVENT_1, "hub", "Event 1"),
        node(EVENT_2, "hub", "Event 2"),
        node(PARTNER_HUB, "hub", "Valley Hub", exclusive=partner_exclusive, operator="VRA"),
        node(RIDGE, "repeater", "Ridge Hill", control),
        node(MESA, "repeater", "Mesa Peak", control),
        node(CANYON, "repeater", "Canyon Point", control, exclusive),
        node(PARTNER, "repeater", "Valley", "hub"),
    ]


class VerbCase(AioHTTPTestCase):
    """The verb routes around a demo engine whose simulator applies the link commands sent.

    ``sent`` records every command as (node whose AMI got it, command).
    """

    control = "hub"
    exclusive = True
    nodes = None

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = Settings(demo=True, data_dir=data)
        settings.nodes = self.nodes or network(self.control, self.exclusive)
        auth = AuthStore(data / "smelite.db")
        auth.create_user("ada", "long-password", "admin")
        auth.create_user("op", "long-password", "operator", [CANYON, EVENT_1])
        auth.create_user("vra", "long-password", "operator", [PARTNER_HUB])
        auth.create_user("vic", "long-password", "viewer")
        self.log = ActionLog(data / "actions.db")
        self.engine = Engine(settings, auth, NodeDirectory(data / "astdb.txt", data / "asdb.txt", "", 15), None, self.log)
        read_only = frozenset({PARTNER}) if self.control == "direct" else demo_network.READ_ONLY
        self.links = self.engine.demo_links = LiveLinks(connect_seconds=0.3, read_only=read_only)
        self.engine.verbs.confirm_poll = 0.05
        self.sent = []
        self.on_send = None
        answer = self.engine.run_command

        async def recorded(command, local):
            self.sent.append((local, command))
            if self.on_send:
                reply = self.on_send(command, local)
                if reply is not None:
                    return reply
            return await answer(command, local)

        self.engine.run_command = recorded
        self.tokens = {name: auth.create_session(auth.get_user(name)) for name in ("ada", "op", "vra", "vic")}
        app = web.Application(middlewares=[guard])
        app["engine"] = self.engine
        for path, handler in VERB_ROUTES.items():
            app.router.add_post(path, handler)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        await self.engine.close()
        self.engine.auth.close()
        self.tmp.cleanup()

    async def post(self, verb, user="ada", **body):
        response = await self.client.post(f"/api/network/{verb}", json=body, headers={"Cookie": f"smelite={self.tokens[user]}"})
        return response.status, await response.json()

    def linked(self, a):
        return {conn["node"]: conn["state"] for conn in demo.snapshot(a, links=self.links)["conns"]}

    def entries(self):
        return [(row["user"], row["action"], row["node"], row["target"], row["result"]) for row in reversed(self.log.recent())]


class HubControlTests(VerbCase):
    """control = hub: the hubs dial and drop the repeater."""

    async def test_move_connects_from_the_new_hub_waits_then_drops_from_the_old(self):
        seen_at_drop = {}

        def watch(command, local):
            if " ilink 11 " in command:
                seen_at_drop.update(self.linked(EVENT_1))

        self.on_send = watch
        status, data = await self.post("move", node=CANYON, target=EVENT_1)
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.sent, [
            (EVENT_1, f"rpt cmd {EVENT_1} ilink 13 {CANYON}"),
            (HUB, f"rpt cmd {HUB} ilink 11 {CANYON}"),
        ])
        # The old link was dropped only once the new one was up.
        self.assertEqual(seen_at_drop.get(CANYON), "ESTABLISHED")
        self.assertEqual(set(self.linked(CANYON)), {EVENT_1})
        self.assertEqual(data["message"], "Moved Canyon Point to Event 1")
        self.assertEqual(self.entries(), [("ada", "move", CANYON, EVENT_1, "done")])

    async def test_a_refused_connect_keeps_the_old_link_and_reports_failure(self):
        self.on_send = lambda command, local: "Error: no such node" if " ilink 13 " in command else None
        status, data = await self.post("move", node=CANYON, target=EVENT_1)
        self.assertEqual((status, data["ok"]), (200, False))
        self.assertIn("no such node", data["error"])
        self.assertEqual(self.sent, [(EVENT_1, f"rpt cmd {EVENT_1} ilink 13 {CANYON}")])
        self.assertEqual(set(self.linked(CANYON)), {HUB})
        self.assertEqual(self.entries(), [("ada", "move", CANYON, EVENT_1, "failed")])

    async def test_a_link_that_never_comes_up_is_cancelled_and_nothing_is_dropped(self):
        self.engine.verbs.confirm_seconds = 0.2
        # Asterisk accepts the connect, but the link never establishes.
        self.on_send = lambda command, local: "OK" if " ilink 13 " in command else None
        status, data = await self.post("move", node=CANYON, target=EVENT_1)
        self.assertEqual((status, data["ok"]), (200, False))
        self.assertEqual(self.sent, [
            (EVENT_1, f"rpt cmd {EVENT_1} ilink 13 {CANYON}"),
            (EVENT_1, f"rpt cmd {EVENT_1} ilink 11 {CANYON}"),
        ])
        self.assertEqual(set(self.linked(CANYON)), {HUB})
        self.assertEqual(self.entries()[-1][-1], "failed")
        # A failed move leaves nothing to undo.
        status, _ = await self.post("undo")
        self.assertEqual(status, 400)

    async def test_undo_moves_it_back(self):
        await self.post("move", node=CANYON, target=EVENT_1)
        self.sent.clear()
        status, data = await self.post("undo")
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.sent, [
            (HUB, f"rpt cmd {HUB} ilink 13 {CANYON}"),
            (EVENT_1, f"rpt cmd {EVENT_1} ilink 11 {CANYON}"),
        ])
        self.assertEqual(set(self.linked(CANYON)), {HUB})
        self.assertEqual(data["undo"], 0)
        self.assertEqual(self.entries()[-1], ("ada", "undo", CANYON, EVENT_1, "done"))
        # Used once.
        self.assertEqual((await self.post("undo"))[0], 400)

    async def test_undo_is_per_user_and_runs_out(self):
        await self.post("move", node=CANYON, target=EVENT_1)
        self.assertEqual((await self.post("undo", user="op"))[0], 400)
        clock = self.engine.verbs.clock
        self.engine.verbs.clock = lambda: clock() + 60
        self.sent.clear()
        status, data = await self.post("undo")
        self.assertEqual(status, 400)
        self.assertIn("nothing to undo", data["error"])
        self.assertEqual(self.sent, [])

    async def test_undo_is_refused_once_someone_else_has_moved_the_repeater(self):
        await self.post("move", node=CANYON, target=EVENT_1)
        # Someone else moves it on to Event 2 (another browser, or the node's own console).
        demo.command_result(f"rpt cmd {EVENT_2} ilink 13 {CANYON}", EVENT_2, self.links)
        demo.command_result(f"rpt cmd {EVENT_1} ilink 11 {CANYON}", EVENT_1, self.links)
        await asyncio.sleep(0.4)
        self.sent.clear()
        status, data = await self.post("undo")
        self.assertEqual(status, 400)
        self.assertIn("Canyon Point has changed since", data["error"])
        self.assertEqual(self.sent, [])
        self.assertEqual(set(self.linked(CANYON)), {EVENT_2})
        self.assertEqual(self.entries()[-1][1::3], ("undo", "refused"))

    async def test_undo_that_would_leave_a_repeater_in_no_hub_asks_first(self):
        await self.post("disconnect", node=MESA, confirm=True)
        await self.post("move", node=MESA, target=EVENT_1)
        self.sent.clear()
        status, data = await self.post("undo")
        self.assertEqual((status, data["ok"]), (200, False))
        self.assertEqual(data["confirm"], "Undo leaves Mesa Peak in no hub. Undo anyway?")
        self.assertEqual(self.sent, [])
        # Asking used nothing up: the answer carries it out.
        status, data = await self.post("undo", confirm=True)
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.sent, [(EVENT_1, f"rpt cmd {EVENT_1} ilink 11 {MESA}")])
        self.assertEqual(self.linked(MESA), {})

    async def test_undo_drops_only_what_is_still_there(self):
        await self.post("add", node=EVENT_2, target=OUTSIDE)
        demo.command_result(f"rpt cmd {EVENT_2} ilink 11 {OUTSIDE}", EVENT_2, self.links)
        self.sent.clear()
        status, data = await self.post("undo")
        self.assertEqual(status, 400)
        self.assertIn("nothing left to undo", data["error"])
        self.assertEqual(self.sent, [])

    async def test_a_viewer_is_refused(self):
        status, _ = await self.post("move", user="vic", node=CANYON, target=EVENT_1)
        self.assertEqual(status, 401)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.entries(), [("vic", "move", CANYON, EVENT_1, "refused")])

    async def test_an_operator_is_refused_outside_their_nodes(self):
        # op may control Canyon Point and Event 1, but not the Hub it would leave.
        status, _ = await self.post("move", user="op", node=CANYON, target=EVENT_1)
        self.assertEqual(status, 403)
        status, _ = await self.post("move", user="op", node=RIDGE, target=EVENT_1)
        self.assertEqual(status, 403)
        self.assertEqual(self.sent, [])
        self.assertEqual([row[-1] for row in self.entries()], ["refused", "refused"])

    async def test_an_operator_may_act_on_their_own_nodes(self):
        await self.post("move", node=CANYON, target=EVENT_1)
        status, data = await self.post("remove", user="op", node=EVENT_1, target=CANYON, confirm=True)
        self.assertEqual((status, data["ok"]), (200, True), data)

    async def test_hub_control_cannot_move_a_repeater_onto_an_outside_node(self):
        status, data = await self.post("move", node=CANYON, target=OUTSIDE, confirm=True)
        self.assertEqual(status, 400)
        self.assertIn("control = hub", data["error"])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.entries(), [("ada", "move", CANYON, OUTSIDE, "refused")])

    async def test_removing_a_repeater_from_its_only_hub_asks_first(self):
        status, data = await self.post("remove", node=HUB, target=CANYON)
        self.assertEqual((status, data["ok"]), (200, False))
        self.assertEqual(data["confirm"], "Remove Canyon Point from Hub?")
        self.assertEqual((self.sent, self.entries()), ([], []))
        status, data = await self.post("remove", node=HUB, target=CANYON, confirm=True)
        self.assertEqual((status, data["ok"], data["undo"]), (200, True, 10.0))
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 11 {CANYON}")])
        self.assertEqual(self.entries(), [("ada", "remove from hub", HUB, CANYON, "done")])
        await self.post("undo")
        self.assertEqual(set(self.linked(CANYON)), {HUB})

    async def test_add_and_remove_an_outside_node_without_asking(self):
        status, data = await self.post("add", node=EVENT_2, target=OUTSIDE)
        self.assertEqual((status, data["ok"], data["message"]), (200, True, f"Added {OUTSIDE} to Event 2"))
        status, data = await self.post("remove", node=EVENT_2, target=OUTSIDE)
        self.assertEqual((status, data["ok"]), (200, True))
        self.assertEqual(self.sent, [
            (EVENT_2, f"rpt cmd {EVENT_2} ilink 13 {OUTSIDE}"),
            (EVENT_2, f"rpt cmd {EVENT_2} ilink 11 {OUTSIDE}"),
        ])
        self.assertNotIn(OUTSIDE, self.linked(EVENT_2))

    async def test_undo_restores_a_monitor_link_as_monitor(self):
        await self.post("remove", node=HUB, target=MONITOR)
        await self.post("undo")
        self.assertEqual(self.sent[-1], (HUB, f"rpt cmd {HUB} ilink 12 {MONITOR}"))

    async def test_adding_a_repeater_to_a_hub_moves_it(self):
        status, data = await self.post("add", node=EVENT_2, target=RIDGE)
        self.assertEqual((status, data["message"]), (200, "Moved Ridge Hill to Event 2"))
        self.assertEqual(set(self.linked(RIDGE)), {EVENT_2})

    async def test_disconnect_asks_then_drops_it_from_every_hub(self):
        status, data = await self.post("disconnect", node=MESA)
        self.assertEqual(data["confirm"], "Disconnect Mesa Peak? It will be in no hub.")
        self.assertEqual(self.sent, [])
        status, data = await self.post("disconnect", node=MESA, confirm=True)
        self.assertEqual((status, data["ok"]), (200, True))
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 11 {MESA}")])
        self.assertEqual(self.linked(MESA), {})
        self.assertEqual(self.entries(), [("ada", "disconnect repeater", MESA, "", "done")])
        await self.post("undo")
        self.assertEqual(set(self.linked(MESA)), {HUB})

    async def test_hub_control_leaves_a_repeaters_outside_links_alone(self):
        self.links.links = [link for link in self.links.links if link.window is None] + [demo_network.Link(CANYON, OUTSIDE)]
        await self.post("disconnect", node=CANYON, confirm=True)
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 11 {CANYON}")])
        self.assertEqual(set(self.linked(CANYON)), {OUTSIDE})

    async def test_an_unreadable_repeater_is_moved_from_what_the_hubs_see(self):
        poll = self.engine._poll_node

        async def canyon_down(node_id):
            if node_id == CANYON:
                return {"node": CANYON, "online": False, "conns": [], "error": "Asterisk manager is not answering"}
            return await poll(node_id)

        self.engine._poll_node = canyon_down
        status, data = await self.post("move", node=CANYON, target=EVENT_1)
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.sent, [
            (EVENT_1, f"rpt cmd {EVENT_1} ilink 13 {CANYON}"),
            (HUB, f"rpt cmd {HUB} ilink 11 {CANYON}"),
        ])

    async def test_a_second_change_waits_for_the_first(self):
        first = asyncio.create_task(self.post("move", node=CANYON, target=EVENT_1))
        await asyncio.sleep(0.05)
        status, data = await self.post("move", node=CANYON, target=EVENT_2)
        self.assertEqual(status, 400)
        self.assertIn("still running", data["error"])
        self.assertTrue((await first)[1]["ok"])

    async def test_bad_targets_are_refused_before_anything_is_sent(self):
        for verb, body in (
            ("move", {"node": HUB, "target": EVENT_1}),  # not a repeater
            ("move", {"node": CANYON, "target": HUB}),  # already there
            ("move", {"node": CANYON, "target": "x;reboot"}),
            ("add", {"node": RIDGE, "target": OUTSIDE}),  # not a hub
            ("remove", {"node": HUB, "target": "N0APP"}),
            ("remove", {"node": EVENT_2, "target": OUTSIDE}),  # not connected
        ):
            status, _ = await self.post(verb, **body)
            self.assertEqual(status, 400, (verb, body))
        self.assertEqual(self.sent, [])


class DirectControlTests(VerbCase):
    """control = direct: the repeater's own login dials and drops."""

    control = "direct"

    async def test_move_is_sent_to_the_repeater(self):
        status, data = await self.post("move", node=CANYON, target=EVENT_1)
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.sent, [
            (CANYON, f"rpt cmd {CANYON} ilink 13 {EVENT_1}"),
            (CANYON, f"rpt cmd {CANYON} ilink 11 {HUB}"),
        ])
        self.assertEqual(set(self.linked(CANYON)), {EVENT_1})

    async def test_move_onto_an_outside_node_asks_then_replaces_the_hub_link(self):
        status, data = await self.post("move", node=CANYON, target=OUTSIDE)
        self.assertEqual(data["confirm"], f"Canyon Point will be in no hub. Move it to {OUTSIDE}?")
        status, data = await self.post("move", node=CANYON, target=OUTSIDE, confirm=True)
        self.assertTrue(data["ok"], data)
        self.assertEqual(set(self.linked(CANYON)), {OUTSIDE})
        await self.post("undo")
        self.assertEqual(set(self.linked(CANYON)), {HUB})

    async def test_removing_a_repeater_is_sent_to_the_repeater(self):
        await self.post("remove", node=HUB, target=RIDGE, confirm=True)
        self.assertEqual(self.sent, [(RIDGE, f"rpt cmd {RIDGE} ilink 11 {HUB}")])

    async def test_disconnect_drops_every_link(self):
        await self.post("move", node=CANYON, target=OUTSIDE, confirm=True)
        await self.post("add", node=EVENT_2, target=CANYON)
        self.sent.clear()
        await self.post("disconnect", node=CANYON, confirm=True)
        self.assertEqual(sorted(self.sent), sorted([
            (CANYON, f"rpt cmd {CANYON} ilink 11 {EVENT_2}"),
            (CANYON, f"rpt cmd {CANYON} ilink 11 {OUTSIDE}"),
        ]))
        self.assertEqual(self.linked(CANYON), {})


class NotExclusiveTests(VerbCase):
    """exclusive = no: Move is Add, and nothing is dropped."""

    exclusive = False

    async def test_move_adds_the_hub_and_keeps_the_old_one(self):
        status, data = await self.post("move", node=CANYON, target=EVENT_1)
        self.assertEqual((status, data["message"]), (200, "Added Canyon Point to Event 1"))
        self.assertEqual(self.sent, [(EVENT_1, f"rpt cmd {EVENT_1} ilink 13 {CANYON}")])
        self.assertEqual(set(self.linked(CANYON)), {HUB, EVENT_1})
        await self.post("undo")
        self.assertEqual(set(self.linked(CANYON)), {HUB})


class PartnerHubTests(VerbCase):
    """A partner hub (a hub with an operator tag) joins, leaves and visits like a repeater moves."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        # Out of the demo's join window, whatever the clock says; join() puts it in.
        self.links.links = [link for link in self.links.links if link.window is None]

    def join(self, hub=HUB):
        self.links.links.append(demo_network.Link(PARTNER_HUB, hub))

    def partner_hub_links(self):
        return set(self.linked(PARTNER_HUB))

    async def test_adding_the_partner_hub_to_a_club_hub_joins_it_from_its_own_login(self):
        status, data = await self.post("add", node=HUB, target=PARTNER_HUB)
        self.assertEqual((status, data["ok"], data["message"]), (200, True, "Added Valley Hub to Hub"), data)
        self.assertEqual(self.sent, [(PARTNER_HUB, f"rpt cmd {PARTNER_HUB} ilink 13 {HUB}")])
        self.assertEqual(self.linked(HUB)[PARTNER_HUB], "ESTABLISHED")
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION, HUB})
        # Logged as the Move it became, as for a repeater added to a hub.
        self.assertEqual(self.entries(), [("ada", "add to hub", PARTNER_HUB, HUB, "done")])
        await self.post("undo")
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION})

    async def test_adding_a_club_hub_on_the_partner_hubs_card_joins_it_too(self):
        status, data = await self.post("add", node=PARTNER_HUB, target=HUB)
        self.assertEqual((status, data["message"]), (200, "Added Valley Hub to Hub"), data)
        self.assertEqual(self.sent, [(PARTNER_HUB, f"rpt cmd {PARTNER_HUB} ilink 13 {HUB}")])

    async def test_removing_the_partner_hub_from_the_club_hub_does_not_ask(self):
        self.join()
        status, data = await self.post("remove", node=HUB, target=PARTNER_HUB)
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 11 {PARTNER_HUB}")])
        # Its repeater stays in it: dropping the join strands nothing.
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION})
        await self.post("undo")
        self.assertIn(HUB, self.partner_hub_links())

    async def test_moving_the_partner_hub_onto_an_outside_node_leaves_the_club_hub_only(self):
        self.join()
        status, data = await self.post("move", node=PARTNER_HUB, target=OUTSIDE)
        self.assertEqual((status, data["ok"], data["message"]), (200, True, f"Moved Valley Hub to {OUTSIDE}"), data)
        self.assertEqual(self.sent, [
            (PARTNER_HUB, f"rpt cmd {PARTNER_HUB} ilink 13 {OUTSIDE}"),
            (PARTNER_HUB, f"rpt cmd {PARTNER_HUB} ilink 11 {HUB}"),
        ])
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION, OUTSIDE})
        self.sent.clear()
        status, data = await self.post("undo")
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.sent, [
            (PARTNER_HUB, f"rpt cmd {PARTNER_HUB} ilink 13 {HUB}"),
            (PARTNER_HUB, f"rpt cmd {PARTNER_HUB} ilink 11 {OUTSIDE}"),
        ])
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION, HUB})

    async def test_moving_it_between_club_hubs_replaces_the_join(self):
        self.join()
        status, data = await self.post("move", node=PARTNER_HUB, target=EVENT_1)
        self.assertEqual((status, data["message"]), (200, "Moved Valley Hub to Event 1"), data)
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION, EVENT_1})

    async def test_moving_it_back_to_the_club_hub_leaves_the_outside_node(self):
        await self.post("move", node=PARTNER_HUB, target=OUTSIDE)
        status, data = await self.post("move", node=PARTNER_HUB, target=HUB)
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION, OUTSIDE, HUB})

    async def test_undo_is_refused_once_someone_else_has_moved_the_partner_hub(self):
        self.join()
        await self.post("move", node=PARTNER_HUB, target=OUTSIDE)
        demo.command_result(f"rpt cmd {PARTNER_HUB} ilink 13 {EVENT_2}", PARTNER_HUB, self.links)
        await asyncio.sleep(0.4)
        self.sent.clear()
        status, data = await self.post("undo")
        self.assertEqual(status, 400)
        self.assertIn("Valley Hub has changed since (now in Event 2)", data["error"])
        self.assertEqual(self.sent, [])

    async def test_bad_partner_hub_targets_are_refused(self):
        for target in (PARTNER_HUB, PARTNER, PARTNER_STATION):  # itself, a repeater, already linked
            status, _ = await self.post("move", node=PARTNER_HUB, target=target)
            self.assertEqual(status, 400, target)
        self.assertEqual(self.sent, [])

    async def test_a_viewer_is_refused(self):
        status, _ = await self.post("move", user="vic", node=PARTNER_HUB, target=OUTSIDE)
        self.assertEqual(status, 401)
        self.assertEqual(self.sent, [])

    async def test_an_operator_needs_every_node_the_change_touches(self):
        # op controls Canyon Point and Event 1, not the partner hub.
        status, _ = await self.post("add", user="op", node=EVENT_1, target=PARTNER_HUB)
        self.assertEqual(status, 403)
        # vra controls the partner hub only: not the club hub it would join or leave.
        status, _ = await self.post("add", user="vra", node=PARTNER_HUB, target=HUB)
        self.assertEqual(status, 403)
        self.join()
        status, _ = await self.post("move", user="vra", node=PARTNER_HUB, target=OUTSIDE)
        self.assertEqual(status, 403)
        status, _ = await self.post("remove", user="vra", node=HUB, target=PARTNER_HUB)
        self.assertEqual(status, 403)
        self.assertEqual(self.sent, [])

    async def test_an_operator_may_take_their_own_partner_hub_visiting(self):
        status, data = await self.post("move", user="vra", node=PARTNER_HUB, target=OUTSIDE)
        self.assertEqual((status, data["ok"]), (200, True), data)
        status, data = await self.post("undo", user="vra")
        self.assertEqual((status, data["ok"]), (200, True), data)
        self.assertEqual(self.partner_hub_links(), {PARTNER, PARTNER_STATION})


class NotExclusivePartnerHubTests(VerbCase):
    """A partner hub with exclusive = no joins another hub beside the one it is in."""

    nodes = network(partner_exclusive=False)

    async def test_move_adds_and_keeps_the_join(self):
        self.links.links = [link for link in self.links.links if link.window is None] + [demo_network.Link(PARTNER_HUB, HUB)]
        status, data = await self.post("move", node=PARTNER_HUB, target=EVENT_1)
        self.assertEqual((status, data["message"]), (200, "Added Valley Hub to Event 1"), data)
        self.assertEqual(self.sent, [(PARTNER_HUB, f"rpt cmd {PARTNER_HUB} ilink 13 {EVENT_1}")])


class NoRolesTests(VerbCase):
    """A site with no roles has no verbs."""

    nodes = [node("1998"), node("1999")]

    async def test_every_verb_is_missing_and_sends_nothing(self):
        for verb in ("move", "add", "remove", "disconnect", "undo"):
            status, _ = await self.post(verb, node="1998", target="2000", confirm=True)
            self.assertEqual(status, 404, verb)
        self.assertEqual(self.sent, [])


class OperatorTagWithoutRolesTests(NoRolesTests):
    """An operator tag on a node with no role does nothing: still no verbs."""

    nodes = [node("1998", operator="VRA"), node("1999")]


if __name__ == "__main__":
    unittest.main()
