"""Node roles, labels and operator tags from nodes.ini, and the display order they bring."""

import logging
import tempfile
import textwrap
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.auth import AuthStore
from smelite.config import GroupConfig, NodeConfig, Settings, load_settings
from smelite.monitor import Engine
from smelite.schedule import ScheduleStore
from smelite.server import bootstrap, schedule_get

ROOT = Path(__file__).resolve().parents[1]
HUB_DEMO = ROOT / "config" / "hub-demo" / "smelite.ini"

SMELITE_INI = """\
[server]
demo = yes
data_dir = data
[nodes]
file = nodes.ini
"""


def load_logged(nodes_ini: str):
    """Settings from a throwaway smelite.ini and the given nodes.ini text, plus what loading logged."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "smelite.ini").write_text(SMELITE_INI)
        (folder / "nodes.ini").write_text(textwrap.dedent(nodes_ini))
        messages: list[str] = []
        handler = logging.Handler()
        handler.emit = lambda record: messages.append(record.getMessage())
        logger = logging.getLogger("smelite")
        logger.addHandler(handler)
        try:
            return load_settings(folder / "smelite.ini"), messages
        finally:
            logger.removeHandler(handler)


def load(nodes_ini: str):
    return load_logged(nodes_ini)[0]


NETWORK = """\
[603210]
host = hub.example
role = hub
label = Hub
multinodes = 603214,603215

[603214]
role = hub
label = Event 1

[603215]
label = Event 2
role = hub

[603212]
host = utah.example
role = repeater
label = Utah Hill

[57278]
host = partner.example
role = repeater
label = Partner 449.350
operator = PTR
exclusive = no
control = hub
"""


class NodeRoleConfigTests(unittest.TestCase):
    def test_roles_labels_and_operator_load_for_stanzas(self):
        settings = load(NETWORK)
        hub = settings.node_info("603210")
        self.assertEqual((hub.role, hub.label), ("hub", "Hub"))
        utah = settings.node_info("603212")
        self.assertEqual((utah.role, utah.label, utah.operator), ("repeater", "Utah Hill", ""))
        self.assertTrue(utah.exclusive)
        self.assertEqual(utah.control, "direct")
        partner = settings.node_info("57278")
        self.assertEqual((partner.role, partner.operator, partner.exclusive, partner.control),
                         ("repeater", "PTR", False, "hub"))

    def test_multinodes_take_roles_from_their_own_hostless_section(self):
        settings = load(NETWORK)
        event = settings.node_info("603214")
        self.assertEqual((event.role, event.label), ("hub", "Event 1"))
        self.assertEqual(settings.node_info("603215").label, "Event 2")
        # Still one AMI login: the event hubs share the hub's stanza.
        self.assertIs(settings.node_by_id("603214"), settings.node_by_id("603210"))
        self.assertEqual([node.node for node in settings.nodes], ["603210", "603212", "57278"])

    def test_has_roles(self):
        self.assertTrue(load(NETWORK).has_roles())
        self.assertFalse(load("[1998]\nhost = a\nlabel = Demo\n").has_roles())

    def test_unknown_values_are_ignored_with_a_warning(self):
        settings, logged = load_logged("""\
            [1998]
            host = a
            role = room
            exclusive = maybe
            control = gate
            [1999]
            label = Orphan
            """)
        info = settings.node_info("1998")
        self.assertEqual((info.role, info.exclusive, info.control), ("", True, "direct"))
        self.assertEqual(settings.monitored_ids(), ["1998"])
        warnings = " ".join(logged)
        for word in ("room", "maybe", "gate", "1999"):
            self.assertIn(word, warnings)

    def test_unknown_node_gets_empty_info(self):
        info = load(NETWORK).node_info("41201")
        self.assertEqual((info.role, info.label, info.operator), ("", "", ""))


class NoRolesConfigTests(unittest.TestCase):
    """A site that sets no roles loads and orders exactly as before."""

    OLD = """\
        [1999]
        host = a
        label = Second
        multinodes = 2500
        [Hubs]
        nodes = 1999,1998
        [1998]
        host = b
        """

    def test_old_config_loads_as_before(self):
        settings, logged = load_logged(self.OLD)
        self.assertEqual(settings.monitored_ids(), ["1999", "2500", "1998"])
        self.assertEqual(settings.node_by_id("1999").label, "Second")
        self.assertEqual(settings.node_info("1999").label, "Second")
        self.assertEqual(settings.node_info("2500").label, "")
        self.assertEqual([group.name for group in settings.groups], ["Hubs"])
        self.assertEqual(logged, [])

    def test_order_stays_numeric_public_first(self):
        self.assertEqual(load(self.OLD).display_order(), ["2500", "1998", "1999"])

    def test_stock_demo_config_has_no_roles(self):
        self.assertFalse(load_settings(ROOT / "config" / "smelite.ini").has_roles())


class DisplayOrderTests(unittest.TestCase):
    def test_order_follows_the_file_when_roles_are_set(self):
        # Each stanza, then the nodes it lists in multinodes, in file order.
        self.assertEqual(load(NETWORK).display_order(), ["603210", "603214", "603215", "603212", "57278"])

    def test_order_key_puts_unknown_nodes_last_in_numeric_order(self):
        settings = load(NETWORK)
        ids = ["41201", "57278", "603210", "1999"]
        self.assertEqual(sorted(ids, key=settings.display_key), ["603210", "57278", "41201", "1999"])


class HubDemoRolesTests(unittest.TestCase):
    def test_hub_demo_carries_roles_for_every_network_node(self):
        settings = load_settings(HUB_DEMO)
        self.assertEqual(settings.display_order(), ["1993", "1994", "1995", "1990", "1991", "1992", "1996"])
        self.assertEqual([settings.node_info(node).label for node in ("1993", "1994", "1995")],
                         ["Hub", "Event 1", "Event 2"])
        self.assertEqual({settings.node_info(node).role for node in ("1990", "1991", "1992", "1996")}, {"repeater"})
        self.assertEqual(settings.node_info("1996").operator, "VRA")


@web.middleware
async def no_user(request, handler):
    request["user"] = None
    return await handler(request)


class BootstrapCase(AioHTTPTestCase):
    """/api/bootstrap from a demo engine; subclasses pick the settings."""

    settings = None

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = AuthStore(Path(self.tmp.name) / "smelite.db")
        settings = self.settings or load_settings(HUB_DEMO)
        app = web.Application(middlewares=[no_user])
        app["engine"] = Engine(settings, auth=self.auth, directory=None)
        app.router.add_get("/api/bootstrap", bootstrap)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.auth.close()
        self.tmp.cleanup()

    async def boot(self):
        response = await self.client.get("/api/bootstrap")
        self.assertEqual(response.status, 200)
        return await response.json()


class BootstrapTests(BootstrapCase):
    async def test_nodes_come_in_file_order_with_roles(self):
        data = await self.boot()
        self.assertTrue(data["network"])
        self.assertEqual([node["id"] for node in data["nodes"]],
                         ["1993", "1994", "1995", "1990", "1991", "1992", "1996"])
        event = next(node for node in data["nodes"] if node["id"] == "1994")
        self.assertEqual((event["role"], event["label"]), ("hub", "Event 1"))
        valley = next(node for node in data["nodes"] if node["id"] == "1996")
        self.assertEqual((valley["role"], valley["label"], valley["operator"]), ("repeater", "Valley", "VRA"))
        self.assertEqual((valley["exclusive"], valley["control"]), (True, "direct"))


class BootstrapWithoutRolesTests(BootstrapCase):
    """No roles: the stock demo's nodes, and numeric order, exactly as before."""

    settings = Settings(demo=True, nodes=[
        NodeConfig(node="1999", host="demo", port=0, user="demo", password="", label="Second demo", extras=["2500"]),
        NodeConfig(node="1998", host="demo", port=0, user="demo", password="", voters=["1998"], label="Demo repeater"),
    ], groups=[GroupConfig(name="Both", nodes=["1999", "1998"])])

    async def test_nodes_stay_in_numeric_order_public_first(self):
        data = await self.boot()
        self.assertFalse(data["network"])
        self.assertEqual([node["id"] for node in data["nodes"]], ["2500", "1998", "1999"])
        self.assertEqual(data["groups"][0]["nodes"], ["1998", "1999"])
        demo_node = next(node for node in data["nodes"] if node["id"] == "1998")
        self.assertEqual(demo_node["label"], "Demo repeater")
        self.assertEqual(demo_node["role"], "")


class ScheduleNodeOrderTests(AioHTTPTestCase):
    """The Schedule dialog's node picker follows the same order as the page."""

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        folder = Path(self.tmp.name)
        self.auth = AuthStore(folder / "smelite.db")
        self.auth.create_user("ada", "long-password", "admin")
        self.store = ScheduleStore(folder / "schedule.db")
        user = self.auth.get_user("ada")

        @web.middleware
        async def admin(request, handler):
            request["user"] = user
            return await handler(request)

        app = web.Application(middlewares=[admin])
        app["engine"] = Engine(load_settings(HUB_DEMO), auth=self.auth, directory=None, schedule=self.store)
        app.router.add_get("/api/schedule", schedule_get)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.auth.close()
        self.store.close()
        self.tmp.cleanup()

    async def test_schedule_lists_nodes_in_file_order(self):
        response = await self.client.get("/api/schedule")
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data["nodes"], ["1993", "1994", "1995", "1990", "1991", "1992", "1996"])


if __name__ == "__main__":
    unittest.main()
