"""Linked wording (fork feature, arakasi1/sm-elite#79), through the HTTP app.

For a Linked node, the app serves how many nodes sit behind it (``linked`` on
its link and on its Last heard rows), which the page shows as "1983 (+113
linked)". The count is the dialer's linked-node count (the figure its card
shows as "N linked") less every node it reaches some other way. Built on
test_link_classes' app, in the hub demo's made-up node numbers.
"""

import sqlite3
from pathlib import Path

import test_link_classes
from smelite.history import HistoryStore
from test_link_classes import HUB, MEMBER_NODE, NET, RIDGE, VISITOR_NODE, ClassApp, conn, snap


def counted(node, linked, *conns):
    """A snapshot that reaches ``linked`` nodes in all, as app_rpt's LinkedNodes counts them."""
    snapshot = snap(node, *conns)
    snapshot.update(direct=len(conns), linked=linked)
    return snapshot


class LinkedCountTests(ClassApp):
    async def test_a_repeaters_own_net_carries_the_nodes_behind_it(self):
        # Ridge Hill left the hub and dialed a net of 114 nodes: the net, and 113 behind it.
        await self.poll(counted(RIDGE, 114, conn(NET, "OUT")))
        data = await self.socket_snapshot(RIDGE)
        self.assertEqual([(row["node"], row["class"], row.get("linked")) for row in data["conns"]],
                         [(NET, "linked", 113)])

    async def test_a_hubs_net_leaves_out_the_nodes_the_hub_reaches_some_other_way(self):
        # Ridge Hill sits in the hub with a visitor of its own; the hub has a visitor too, and a net of 21.
        await self.poll(
            counted(RIDGE, 24, conn(HUB, "OUT"), conn(MEMBER_NODE, "IN")),
            counted(HUB, 24, conn(RIDGE, "IN"), conn(VISITOR_NODE, "IN"), conn(NET, "OUT")),
        )
        data = await self.socket_snapshot(HUB)
        self.assertEqual({row["node"]: row.get("linked") for row in data["conns"]},
                         {RIDGE: None, VISITOR_NODE: None, NET: 20})


class LastHeardCountTests(ClassApp):
    async def heard(self):
        body = await self.get(f"/api/heard?nodes={RIDGE}")
        return [(item["source"], item.get("class"), item.get("linked")) for item in [*body["live"], *body["items"]]]

    async def test_a_nets_over_keeps_the_count_it_had_when_it_keyed(self):
        # Ridge Hill's net has 113 behind it, and a visitor of its own talks too.
        await self.poll(counted(RIDGE, 115, conn(NET, "OUT", ptt=True), conn(VISITOR_NODE, "IN", ptt=True)))
        self.assertEqual(sorted(await self.heard(), key=str), [(NET, "linked", 113), (VISITOR_NODE, "visitor", None)])
        # The net grows while it talks, then the over ends and the link drops: the row keeps its count.
        await self.poll(counted(RIDGE, 131, conn(NET, "OUT", ptt=True), conn(VISITOR_NODE, "IN")))
        await self.poll(counted(RIDGE, 1, conn(VISITOR_NODE, "IN")))
        self.assertEqual(sorted(await self.heard(), key=str), [(NET, "linked", 113), (VISITOR_NODE, "visitor", None)])

    async def test_rows_stored_before_counts_read_as_before(self):
        # A history file from before counts: its Linked rows have a class and no count.
        older = Path(self.tmp.name) / "older.db"
        with sqlite3.connect(older) as db:
            db.executescript(f"""
                CREATE TABLE heard (id INTEGER PRIMARY KEY, node TEXT NOT NULL, source TEXT NOT NULL,
                    desc TEXT NOT NULL DEFAULT '', started REAL NOT NULL, ended REAL NOT NULL,
                    class TEXT NOT NULL DEFAULT '');
                INSERT INTO heard (node, source, started, ended, class) VALUES ('{RIDGE}', '{NET}', 1000, 1004, 'linked');
            """)
        db.close()
        self.history.close()
        self.history = self.engine.history = HistoryStore(older, keep_days=100000)
        self.assertEqual(await self.heard(), [(NET, "linked", None)])


class NoRolesTests(ClassApp):
    """A site with no role keys (the stock demo's nodes) gets no counts, as it gets no classes."""

    SESSIONS = False
    settings = test_link_classes.NoRolesTests.settings

    async def test_no_counts_on_links_or_in_last_heard(self):
        await self.poll(counted("1998", 115, conn("1999", "IN"), conn(NET, "OUT", ptt=True)))
        data = await self.socket_snapshot("1998")
        self.assertEqual([set(row) & {"class", "linked"} for row in data["conns"]], [set(), set()])
        self.assertEqual(data["linked"], 115)
        await self.poll(counted("1998", 1, conn("1999", "IN")))
        body = await self.get("/api/heard?nodes=1998")
        self.assertEqual([(item["source"], set(item) & {"class", "linked"}) for item in body["items"]], [(NET, set())])
