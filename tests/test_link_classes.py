"""Link classes by direction (fork feature, arakasi1/sm-elite#72), through the HTTP app.

A link a hub or repeater dials out is Linked; one that comes in is Club, Partner, Member
or Visitor. Each test builds the app on a scratch data dir, feeds the engine
fake polls in the hub demo's made-up node numbers, and checks what the app
serves: the socket's snapshots, Last heard and connection history. What someone who isn't logged in
gets under ``public = limited`` is in test_public_limited.py.
"""

import csv
import io
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import NodeConfig, load_settings
from smelite.history import HistoryStore
from smelite.monitor import Engine
from smelite.server import bootstrap, forwarded, guard, headers, heard, sessions_csv, sessions_list, websocket
from smelite.sessions import SessionStore
from smelite.statspage import stats_page
from smelite.totals import TotalsStore

REPO = Path(__file__).resolve().parents[1]
HUB_DEMO = REPO / "config" / "hub-demo" / "smelite.ini"
STOCK = REPO / "config" / "smelite.ini"

HUB, EVENT_1, PARTNER_HUB = "1993", "1994", "1997"
RIDGE, MESA = "1990", "1991"
# Outside nodes: one on the hub's allowlist, one that isn't, a net the hub dials out to, and a member the hub dials.
MEMBER_NODE, VISITOR_NODE, NET, MEMBER_DIALED = "1981", "1984", "1983", "1982"
ALLOWLIST = f"/allowlist/{HUB}/{MEMBER_NODE} : on the list\n/allowlist/{HUB}/{MEMBER_DIALED} : on the list too\n"


def conn(node, direction, ptt=False, elapsed="00:10:00", state="ESTABLISHED"):
    return {
        "node": node, "desc": f"Station {node}", "ip": "192.0.2.7", "reconnects": 0, "direction": direction,
        "elapsed": elapsed, "state": state, "mode": "Transceive", "ptt": ptt, "since_key": 1 if ptt else -1,
        "since_unkey": -1,
    }


def snap(node, *conns):
    return {"node": node, "desc": "", "online": True, "rx_keyed": False, "tx_keyed": False, "conns": list(conns)}


# One moment on the hub: links in both directions.
HUB_LINKS = (
    conn(RIDGE, "IN"),  # our repeater dialed in
    conn(MESA, "OUT"),  # control = hub: the hub dialed our repeater
    conn(PARTNER_HUB, "IN"),  # the partner's hub dialed in
    conn(MEMBER_NODE, "IN"),
    conn(VISITOR_NODE, "IN"),
    conn(NET, "OUT"),
    conn(MEMBER_DIALED, "OUT"),
)
HUB_CLASSES = {
    RIDGE: "club", MESA: "club", PARTNER_HUB: "partner", MEMBER_NODE: "member", VISITOR_NODE: "visitor",
    NET: "linked", MEMBER_DIALED: "linked",
}


class ClassApp(AioHTTPTestCase):
    """The hub demo's nodes on a real (not demo) engine, with Last heard and connection history on."""

    SESSIONS = True

    def settings(self):
        return load_settings(HUB_DEMO)

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = self.settings()
        settings.demo = False
        settings.data_dir = data
        settings.history_enabled = True
        settings.sessions_enabled = self.SESSIONS
        self.auth = AuthStore(data / "smelite.db")
        self.history = HistoryStore(data / "history.db")
        self.store = SessionStore(data / "sessions.db")
        self.totals = TotalsStore(data / "totals.db")
        self.engine = Engine(
            settings, auth=self.auth, directory=NodeDirectory(data / "astdb.txt", data / "private.txt", "", 15),
            history=self.history, sessions=self.store, totals=self.totals,
        )
        self.polls = {}
        self.allowlist = ALLOWLIST

        async def poll_node(node):
            return self.polls.get(node) or snap(node)

        async def run_command(command, local):
            # The fake AMI: each hub's allowlist; this test's hub carries the entries.
            return self.allowlist if local == HUB else ""

        self.engine._poll_node = poll_node
        self.engine.run_command = run_command
        app = web.Application(middlewares=[forwarded, headers, guard])
        app["engine"] = self.engine
        app.router.add_get("/api/bootstrap", bootstrap)
        app.router.add_get("/api/heard", heard)
        app.router.add_get("/api/sessions", sessions_list)
        app.router.add_get("/api/sessions.csv", sessions_csv)
        app.router.add_get("/api/stats", stats_page)
        app.router.add_get("/ws", websocket)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.store.close()
        self.totals.close()
        self.history.close()
        self.auth.close()
        self.tmp.cleanup()

    async def poll(self, *snapshots):
        """The engine polls these snapshots, in order, as it would on a live site."""
        for snapshot in snapshots:
            self.polls[snapshot["node"]] = snapshot
            await self.engine._poll_group([snapshot["node"]], set(self.engine.settings.monitored_ids()))

    async def socket_snapshot(self, node, public="read", token=None):
        """The snapshot of ``node`` a freshly subscribed page receives."""
        self.engine.settings.public = public
        socket = await self.client.ws_connect("/ws", headers={"Cookie": f"smelite={token}"} if token else {})
        await socket.send_json({"action": "subscribe", "nodes": [node]})
        try:
            while True:
                message = await socket.receive_json(timeout=5)
                if message["type"] == "snapshot" and str(message["data"]["node"]) == node:
                    return message["data"]
        finally:
            await socket.close()

    async def get(self, path, public="read", token=None):
        self.engine.settings.public = public
        response = await self.client.get(path, headers={"Cookie": f"smelite={token}"} if token else {})
        self.assertEqual(response.status, 200, path)
        return await response.json()

    def log_in(self, role):
        self.auth.create_user(role, "long-password", role)
        return self.auth.create_session(self.auth.get_user(role))


class HubRowClassTests(ClassApp):
    async def test_each_link_on_a_hub_carries_its_class_by_direction(self):
        await self.engine.refresh_members()
        await self.poll(snap(HUB, *HUB_LINKS))
        data = await self.socket_snapshot(HUB)
        self.assertEqual({row["node"]: row["class"] for row in data["conns"]}, HUB_CLASSES)


class SessionClassTests(ClassApp):
    async def test_sessions_get_the_same_class_by_direction(self):
        await self.engine.refresh_members()
        await self.poll(snap(HUB, *HUB_LINKS))
        body = await self.get("/api/sessions", token=self.log_in("viewer"))
        self.assertEqual({item["remote"]: item["class"] for item in body["items"]}, HUB_CLASSES)
        self.assertIn(("1983", "linked"), await self.csv_classes())

    async def test_the_stats_page_counts_linked_and_lists_a_linked_net_among_outside_talkers(self):
        await self.engine.refresh_members()
        await self.poll(snap(HUB, *HUB_LINKS[:-2], conn(NET, "OUT", ptt=True), HUB_LINKS[-1]))
        await self.poll(snap(HUB, *HUB_LINKS))
        body = await self.get("/api/stats?period=day")
        total = body["current"]["total"][HUB]
        self.assertEqual({key: value for key, value in total.items() if key.startswith("sessions_")}, {
            "sessions_club": 2, "sessions_partner": 1, "sessions_linked": 2, "sessions_member": 1, "sessions_visitor": 1,
        })
        self.assertEqual([(item["remote"], item["class"]) for item in body["talkers"]["nodes"][HUB]], [(NET, "linked")])

    async def csv_classes(self):
        """(far end, class) of each row in the CSV download."""
        self.engine.settings.public = "read"
        response = await self.client.get("/api/sessions.csv")
        self.assertEqual(response.status, 200)
        return [(row["node"], row["class"]) for row in csv.DictReader(io.StringIO(await response.text()))]


class LastHeardClassTests(ClassApp):
    async def heard_classes(self, public="read", token=None):
        body = await self.get(f"/api/heard?nodes={HUB},{RIDGE}", public, token)
        return [(item["source"], item.get("class")) for item in [*body["live"], *body["items"]]]

    async def test_a_talker_keeps_the_class_its_link_had_when_it_keyed(self):
        await self.engine.refresh_members()
        # The net is first seen already talking; the member talks too, and Ridge Hill's own receiver.
        await self.poll(snap(HUB, conn(RIDGE, "IN"), conn(NET, "OUT", ptt=True), conn(MEMBER_NODE, "IN", ptt=True)))
        self.assertEqual(sorted(await self.heard_classes()), [(MEMBER_NODE, "member"), (NET, "linked")])
        # The allowlist empties and the net drops in the poll that ends its key-up: what was heard keeps its class.
        self.allowlist = ""
        await self.engine.refresh_members()
        await self.poll(snap(HUB, conn(RIDGE, "IN"), conn(MEMBER_NODE, "IN")))
        ridge = snap(RIDGE, conn(HUB, "OUT"))
        ridge["rx_keyed"] = True
        await self.poll(ridge)
        ridge["rx_keyed"] = False
        await self.poll(ridge)
        found = await self.heard_classes()
        self.assertEqual(sorted(found), [(MEMBER_NODE, "member"), (NET, "linked"), ("local", None)])
        # The member's link is still up, so a new key-up on it is still a Member's.
        await self.poll(snap(HUB, conn(RIDGE, "IN"), conn(MEMBER_NODE, "IN", ptt=True)))
        self.assertIn((MEMBER_NODE, "member"), (await self.heard_classes())[:1])


class WithoutHistoryTests(ClassApp):
    """Class tags don't need connection history, but the allowlists are read only with it, so nobody is a Member."""

    SESSIONS = False

    async def test_hub_rows_carry_classes_with_connection_history_off_and_no_member(self):
        asked = []

        async def run_command(command, local):
            asked.append(command)
            return ALLOWLIST

        self.engine.run_command = run_command
        await self.engine.refresh_members()
        self.assertEqual(asked, [])
        await self.poll(snap(HUB, *HUB_LINKS))
        data = await self.socket_snapshot(HUB)
        self.assertEqual({row["node"]: row["class"] for row in data["conns"]}, {**HUB_CLASSES, MEMBER_NODE: "visitor"})


class DialerTests(ClassApp):
    async def test_a_repeaters_own_dial_out_and_a_hub_to_hub_link_follow_the_rule_as_ordered(self):
        await self.engine.refresh_members()
        # A repeater dials out too: its own link to a net is Linked, and a member it dialed as well.
        await self.poll(snap(RIDGE, conn(HUB, "OUT"), conn(NET, "OUT"), conn(MEMBER_NODE, "OUT"), conn(VISITOR_NODE, "IN")))
        data = await self.socket_snapshot(RIDGE)
        self.assertEqual({row["node"]: row["class"] for row in data["conns"]},
                         {HUB: "club", NET: "linked", MEMBER_NODE: "linked", VISITOR_NODE: "visitor"})
        body = await self.get("/api/sessions", token=self.log_in("viewer"))
        found = {item["remote"]: item["class"] for item in body["items"] if item["node"] == RIDGE}
        self.assertEqual(found, {NET: "linked", MEMBER_NODE: "linked", VISITOR_NODE: "visitor"})
        # Club and Partner come before Linked, so a hub that dials another of ours sees it as Club.
        await self.poll(snap(EVENT_1, conn(HUB, "OUT")), snap(PARTNER_HUB, conn(HUB, "OUT")))
        self.assertEqual((await self.socket_snapshot(EVENT_1))["conns"][0]["class"], "club")
        self.assertEqual((await self.socket_snapshot(PARTNER_HUB))["conns"][0]["class"], "club")

    async def test_a_link_still_connecting_or_with_no_direction_is_never_linked(self):
        await self.poll(snap(HUB, conn(NET, "OUT", state="CONNECTING"), conn(VISITOR_NODE, "")))
        data = await self.socket_snapshot(HUB)
        self.assertNotIn("class", data["conns"][0])
        self.assertEqual(data["conns"][1]["class"], "visitor")

    async def test_the_class_is_fixed_when_the_link_opens(self):
        await self.poll(snap(HUB, conn(MEMBER_NODE, "IN")))
        self.assertEqual((await self.socket_snapshot(HUB))["conns"][0]["class"], "visitor")
        await self.engine.refresh_members()
        await self.poll(snap(HUB, conn(MEMBER_NODE, "IN")))
        self.assertEqual((await self.socket_snapshot(HUB))["conns"][0]["class"], "visitor")
        # Made again, it's decided again.
        await self.poll(snap(HUB))
        await self.poll(snap(HUB, conn(MEMBER_NODE, "IN")))
        self.assertEqual((await self.socket_snapshot(HUB))["conns"][0]["class"], "member")


class NoRolesTests(ClassApp):
    """A site with no role keys (the stock demo's nodes) gets no classes, and reads no allowlist it didn't before."""

    SESSIONS = False

    def settings(self):
        settings = load_settings(STOCK)
        settings.nodes = [
            NodeConfig(node="1998", host="demo", port=0, user="demo", password=""),
            NodeConfig(node="1999", host="demo", port=0, user="demo", password=""),
        ]
        return settings

    async def test_no_classes_on_links_or_in_last_heard(self):
        asked = []

        async def run_command(command, local):
            asked.append(command)
            return ""

        self.engine.run_command = run_command
        await self.engine.refresh_members()
        self.assertEqual(asked, [])
        await self.poll(snap("1998", conn("1999", "IN"), conn(NET, "OUT", ptt=True)))
        data = await self.socket_snapshot("1998")
        self.assertEqual([set(row) & {"class"} for row in data["conns"]], [set(), set()])
        await self.poll(snap("1998", conn("1999", "IN")))
        body = await self.get("/api/heard?nodes=1998")
        self.assertEqual([item["source"] for item in body["items"]], [NET])
        self.assertNotIn("class", body["items"][0])
        startup = await self.get("/api/bootstrap")
        self.assertFalse(startup["network"])


class NoRolesHistoryTests(ClassApp):
    """A site with no roles and connection history on: an outgoing link is classed as before, never Linked."""

    SESSIONS = True
    settings = NoRolesTests.settings

    async def test_an_outgoing_link_is_still_a_visitor_and_no_linked_count_appears(self):
        await self.poll(snap("1998", conn(NET, "OUT"), conn("1999", "OUT")))
        body = await self.get("/api/sessions", token=self.log_in("viewer"))
        self.assertEqual({item["remote"]: item["class"] for item in body["items"]}, {NET: "visitor", "1999": "club"})
        self.engine.settings.stats_page = "yes"
        total = (await self.get("/api/stats?period=day"))["current"]["total"]["1998"]
        self.assertEqual({key: value for key, value in total.items() if key.startswith("sessions_")},
                         {"sessions_visitor": 1, "sessions_club": 1})


class Socket:
    """A websocket stand-in that keeps what it was sent."""

    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class HubDemoTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_hub_demo_has_links_in_both_directions_so_every_class_shows(self):
        # The hub demo has connection history on, so its allowlist makes Members.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = SessionStore(Path(tmp.name) / "sessions.db")
        self.addCleanup(store.close)
        engine = Engine(load_settings(HUB_DEMO), auth=None, directory=None, sessions=store)
        await engine.refresh_members()
        nodes = set(engine.settings.monitored_ids())
        socket = Socket()
        engine.hub.add(socket)
        engine.hub.subscribe(socket, nodes)
        for group in engine._host_groups(nodes):
            await engine._poll_group(group, nodes)
        classes = {
            (item["data"]["node"], row["node"]): row.get("class")
            for item in socket.sent if item["type"] == "snapshot" for row in item["data"]["conns"]
        }
        # The demo's event net control (1983) was dialed by Event 1; the hub's outside node (1981) is on its allowlist.
        self.assertEqual(classes[(EVENT_1, NET)], "linked")
        self.assertEqual(classes[(HUB, MEMBER_NODE)], "member")
        self.assertEqual(classes[(HUB, RIDGE)], "club")
        self.assertIn("visitor", {value for (node, _remote), value in classes.items() if node == HUB})
