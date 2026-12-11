"""Health dot on repeater tiles (arakasi1/sm-elite#49): repeaters' own machine stats, summed up on the server."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from smelite import demo_network
from smelite.config import Settings, load_settings
from smelite.monitor import Engine
from smelite.parser import build_snapshot
from smelite.repeater_health import summary

HUB_DEMO = Path(__file__).resolve().parent.parent / "config" / "hub-demo" / "smelite.ini"

# The node status updater's variables as build_snapshot keeps them (markup already dropped).
PUBLISHED = {
    "cpu_temp": "51 C",
    "cpu_load": "Load Average: 0.11, 0.13, 0.12",
    "cpu_up": "Up 8 hours, 16 minutes",
    "DISK": "Disk - 7.9G 15% used, 48G remains",
    "cpu_cores": "4",
}

# The same, as RptStatus XStat carries them from a node with the gate's node stats on.
XSTAT = "\r\n".join([
    "Response: Success",
    "Var: RPT_RXKEYED=0",
    "Var: cpu_temp=<span style='background-color:lightgreen;'><b><span style='color: black; font-weight: bold;'>"
    "51 C</span></b></span>",
    "Var: cpu_load=Load Average: 0.11, 0.13, 0.12",
    "Var: cpu_up=Up 8 hours, 16 minutes",
    "Var: DISK=Disk - 7.9G 15% used, 48G remains",
    "Var: cpu_cores=4",
    "",
])


class SummaryTests(unittest.TestCase):
    def test_a_polled_node_s_variables_carry_every_figure_the_dot_reads(self):
        snapshot = build_snapshot("1990", XSTAT, "Response: Success\r\n", desc="Ridge Hill")
        self.assertEqual(summary(snapshot["vars"]), summary(PUBLISHED))
        self.assertEqual(snapshot["vars"]["cpu_cores"], "4")

    def test_the_updater_s_figures_and_their_levels(self):
        self.assertEqual(summary(PUBLISHED), {
            "temp_c": 51.0,
            "load": [0.11, 0.13, 0.12],
            "cores": 4,
            "disk_pct": 15,
            "uptime": "8 hours, 16 minutes",
            "levels": {"temp": "ok", "load": "ok", "disk": "ok", "level": "ok"},
        })

    def test_fahrenheit_is_read_as_celsius_against_the_pill_s_limits(self):
        # 154 °F is 67.8 °C: amber from 65 °C. supermon's own 140/158 °F thresholds would call it "warm", not hot.
        found = summary({"cpu_temp": "154 F"})
        self.assertEqual((found["temp_c"], found["levels"]["temp"]), (67.8, "warn"))
        self.assertEqual(summary({"cpu_temp": "172 F"})["levels"]["level"], "crit")
        self.assertEqual(summary({"cpu_temp": "74.9"})["levels"]["temp"], "warn")

    def test_load_is_per_core_and_a_node_that_doesn_t_say_counts_as_one_core(self):
        load = {"cpu_load": "Load Average: 2.40, 1.10, 0.90"}
        self.assertEqual(summary({**load, "cpu_cores": "4"})["levels"]["load"], "ok")
        self.assertEqual(summary({**load, "cpu_cores": "2"})["levels"]["load"], "warn")
        # "²" and a 5000-digit string pass str.isdigit but not int(); they must not stop the poll.
        for cores in (None, "", "0", "four", "-2", "²", "9" * 5000):
            variables = dict(load) if cores is None else {**load, "cpu_cores": cores}
            found = summary(variables)
            self.assertEqual((found["cores"], found["levels"]["load"]), (1, "crit"), cores)

    def test_disk_percent_from_the_updater_s_line(self):
        self.assertEqual(summary({"DISK": "Disk - 29G 85% used, 5G remains"})["levels"]["disk"], "warn")
        self.assertEqual(summary({"DISK": "Disk - 29G 93% used, 2G remains"})["levels"]["level"], "crit")

    def test_a_node_that_publishes_none_of_the_figures_gets_no_dot(self):
        self.assertIsNone(summary({}))
        self.assertIsNone(summary({"WX": "72F", "ALERT": "Flood Watch"}))
        self.assertIsNone(summary({"cpu_temp": "", "cpu_load": "", "DISK": "", "cpu_up": ""}))

    def test_unreadable_figures_count_as_missing(self):
        self.assertIsNone(summary({"cpu_temp": "N/A", "cpu_load": "Load Average: unknown", "DISK": "Disk - 500% used"}))
        found = summary({"cpu_temp": "N/A", "DISK": "Disk - 7.9G 15% used, 48G remains"})
        self.assertEqual(set(found), {"disk_pct", "levels"})
        # Too big for a float: it would go out as Infinity, which the page's JSON.parse refuses.
        self.assertIsNone(summary({"cpu_temp": "9" * 400, "cpu_load": "Load Average: " + "9" * 400}))

    def test_quotes_from_the_bundled_updater_are_dropped(self):
        # deploy/ast_node_status_update.py sets cpu_up="Up ...", and quotes cpu_load and DISK too.
        found = summary({"cpu_up": '"Up 2 days, 4 hours"', "cpu_load": '"Load Average: 0.11, 0.13, 0.12"',
                         "DISK": '"Disk - 7.9G 15% used, 48G remains"'})
        self.assertEqual((found["uptime"], found["load"], found["disk_pct"]), ("2 days, 4 hours", [0.11, 0.13, 0.12], 15))

    def test_hostile_figures_are_bounded_and_not_misread(self):
        # A node's values are trusted less than the server: a long cpu_temp must not stall the poll.
        import time
        started = time.monotonic()
        summary({"cpu_temp": "1" * 32000 + "x", "DISK": "Disk - 1G 15% used"})
        self.assertLess(time.monotonic() - started, 0.5)
        # "1000%" is not 0% (the search must not start inside the number).
        self.assertNotIn("disk_pct", summary({"DISK": "Disk - 9G 1000% used", "cpu_load": "Load Average: 0.1"}))

    def test_uptime_alone_gives_no_dot(self):
        # A dot's colour needs a figure with limits: temperature, load or disk.
        self.assertIsNone(summary({"cpu_up": "Up 3 days, 2 hours"}))
        self.assertIsNone(summary({"cpu_up": "Up 3 days", "cpu_cores": "4"}))



class Page:
    """A socket on the engine's hub that records what it is sent."""

    def __init__(self):
        self.messages = []

    async def send_json(self, payload):
        self.messages.append(payload)

    def health(self):
        return [(message["node"], message["data"]) for message in self.messages if message["type"] == "repeater_health"]


class EngineTests(unittest.IsolatedAsyncioTestCase):
    """What a poll publishes, in the hub demo and the stock demo (demo nodes answer at once, so nothing waits)."""

    def engine(self, settings):
        self.built = Engine(settings, auth=None, directory=SimpleNamespace(rows={}))
        return self.built

    async def asyncTearDown(self):
        await self.built.close()

    def page(self, nodes, sees_host=True):
        page = Page()
        self.built.hub.add(page)
        if sees_host:
            self.built.hub.show_host(page)
        self.built.hub.subscribe(page, set(nodes))
        return page

    async def test_repeaters_that_publish_get_a_dot_on_change_and_others_none(self):
        engine = self.engine(load_settings(HUB_DEMO))
        nodes = ["1990", "1991", "1992", "1993", "1996"]
        page = self.page(nodes)
        for _ in range(2):
            await engine._poll_group(nodes, set(nodes))
        levels = {node: data["levels"]["level"] for node, data in page.health()}
        # Ridge Hill green, Mesa Peak amber, Valley red; Canyon Point publishes nothing; the hub is no repeater.
        self.assertEqual(levels, {"1990": "ok", "1991": "warn", "1996": "crit"})
        self.assertEqual(len(page.health()), 3, "the second poll changed nothing, so sent nothing")
        for message in page.messages:
            if message["type"] == "snapshot":
                self.assertNotIn("vars", message["data"])

    async def test_a_page_that_may_not_see_host_figures_gets_no_dot(self):
        engine = self.engine(load_settings(HUB_DEMO))
        page = self.page(["1990"], sees_host=False)
        await engine._poll_group(["1990"], {"1990"})
        self.assertEqual(page.health(), [])
        await engine.hub.replay(page)
        self.assertEqual(page.health(), [])
        self.assertIn("snapshot", [message["type"] for message in page.messages])

    async def test_the_replay_carries_the_dot_and_a_node_that_stops_publishing_clears_it(self):
        engine = self.engine(load_settings(HUB_DEMO))
        await engine._poll_group(["1990"], {"1990"})
        page = self.page(["1990"])
        await engine.hub.replay(page)
        self.assertEqual([node for node, _data in page.health()], ["1990"])
        with mock.patch.dict(demo_network.VARS, {demo_network.RIDGE: {"WX": "72F"}}):
            await engine._poll_group(["1990"], {"1990"})
        self.assertEqual(page.health()[-1], ("1990", None))
        later = self.page(["1990"])
        await engine.hub.replay(later)
        self.assertEqual(later.health(), [])

    async def test_a_site_with_no_roles_never_sends_a_dot(self):
        # The stock demo's nodes publish a temperature and disk, but have no role.
        engine = self.engine(Settings(demo=True))
        page = self.page(["1998", "1999"])
        await engine._poll_group(["1998", "1999"], {"1998", "1999"})
        self.assertEqual(page.health(), [])
        self.assertIn("snapshot", [message["type"] for message in page.messages])


if __name__ == "__main__":
    unittest.main()
