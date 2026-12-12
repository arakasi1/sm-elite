"""Nets (fork feature): a QSO lasting at least ``net_minutes`` counts as a net, apart from the QSOs."""

import tempfile
import unittest
from pathlib import Path

from smelite.config import Settings, load_settings
from smelite.history import HistoryStore, Keyup
from smelite.monitor import Engine
from smelite.totals import TotalsStore
from test_qsos import EVENT, HUB, MESA, RIDGE, QsoCase, at, network_settings, over, stock_settings
from test_stats_page import StatsApiCase
from test_stats_page import stock_settings as stats_stock_settings


def net(started, minutes, repeaters=(RIDGE, MESA)):
    """Overs every four minutes for ``minutes``: one QSO that long, never quiet for five minutes."""
    last = started + minutes * 60 - 5
    count = int((last - started) // 240) + 1
    items = [over(repeaters[index % len(repeaters)], started + index * 240) for index in range(count)]
    if items[-1]["started"] < last:
        items.append(over(repeaters[0], last))
    return items


class CountTests(QsoCase):
    def test_a_qso_lasting_net_minutes_is_a_net_and_a_shorter_one_a_qso(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*net(noon, 31))
        self.send(over(RIDGE, noon + 3600), over(MESA, noon + 3630))
        now = noon + 7200
        self.assertEqual((self.on(now, HUB), self.on(now, HUB, "nets")), (1, 1))

    def test_a_qso_just_short_of_net_minutes_is_a_qso(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*net(noon, 29))
        self.assertEqual((self.on(noon + 7200, HUB), self.on(noon + 7200, HUB, "nets")), (1, 0))

    def test_the_setting_decides_how_long_a_net_is(self):
        noon = at("2026-12-09T12:00:00")
        self.totals = self.make(net_minutes=10)
        self.send(*net(noon, 12))
        self.assertEqual((self.on(noon + 7200, HUB), self.on(noon + 7200, HUB, "nets")), (0, 1))

    def test_a_qso_becomes_a_net_while_it_runs(self):
        noon = at("2026-12-09T12:00:00")
        items = net(noon, 40)
        self.send(*items[:3])
        self.assertEqual((self.on(noon + 600, HUB), self.on(noon + 600, HUB, "nets")), (1, 0))
        self.send(*items[3:])
        self.assertEqual((self.on(noon + 7200, HUB), self.on(noon + 7200, HUB, "nets")), (0, 1))

    def test_each_hub_counts_its_own_nets(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*net(noon, 31))
        self.send(over(EVENT, noon, hubs=[EVENT]), over(EVENT, noon + 30, hubs=[EVENT]))
        self.assertEqual((self.on(noon + 7200, HUB, "nets"), self.on(noon + 7200, EVENT, "nets")), (1, 0))
        self.assertEqual(self.on(noon + 7200, EVENT), 1)


class RepeaterTests(QsoCase):
    def test_a_repeater_counts_the_nets_it_took_part_in_apart_from_its_qsos(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*net(noon, 45, repeaters=(RIDGE,)))
        self.send(over(MESA, noon + 3600), over(RIDGE, noon + 3630))
        now = noon + 7200
        self.assertEqual((self.on(now, RIDGE), self.on(now, RIDGE, "nets")), (1, 1))
        self.assertEqual((self.on(now, MESA), self.on(now, MESA, "nets")), (1, 0))

    def test_a_repeater_joining_a_net_late_took_part_in_the_net(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*net(noon, 45, repeaters=(RIDGE,)), over(MESA, noon + 45 * 60 + 60))
        self.assertEqual((self.on(noon + 7200, MESA), self.on(noon + 7200, MESA, "nets")), (0, 1))


class LengthTests(QsoCase):
    """A net's length is left out of the QSOs' total and longest, so the average QSO is of QSOs."""

    def test_net_length_apart_from_the_qsos(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*net(noon, 31))
        self.send(over(RIDGE, noon + 3600), over(MESA, noon + 3630))
        now = noon + 7200
        figures = [self.on(now, HUB, metric) for metric in ("qso_seconds", "qso_longest_seconds", "net_seconds")]
        self.assertEqual(figures, [35, 35, 31 * 60])

    def test_a_day_of_nets_only_has_no_longest_qso(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*net(noon, 31))
        self.assertEqual((self.on(noon + 7200, HUB, "qso_longest_seconds"), self.on(noon + 7200, HUB, "qsos")), (0, 0))

    def test_nets_by_day_over_a_range(self):
        for day, minutes in (("2026-12-07", 31), ("2026-12-08", 10), ("2026-12-09", 60)):
            self.send(*net(at(f"{day}T12:00:00"), minutes))
        found = self.totals.range("2026-12-07", "2026-12-09")
        self.assertEqual([period["nodes"][HUB]["nets"] for period in found["periods"]], [1, 0, 1])
        self.assertEqual([period["nodes"][HUB]["qsos"] for period in found["periods"]], [0, 1, 0])
        total = found["total"][HUB]
        self.assertEqual((total["qsos"], total["nets"], total["qso_longest_seconds"]), (1, 2, 600))


class ReadTimeTests(QsoCase):
    """Nets are told from QSOs when the counts are read, so a new setting applies to the days already counted."""

    def test_a_new_net_minutes_applies_to_days_already_counted(self):
        noon = at("2026-12-08T12:00:00")
        self.send(*net(noon, 20))
        self.totals = self.make(net_minutes=15)
        total = self.totals.range("2026-12-08", "2026-12-08")["total"][HUB]
        self.assertEqual((total["qsos"], total["nets"]), (0, 1))

    def test_days_counted_before_lengths_were_kept_are_all_qsos(self):
        # A day as the totals held it before nets: QSO figures and no lengths.
        self.store.add({("2026-12-01", HUB, "qsos"): 3, ("2026-12-01", HUB, "qso_seconds"): 9000,
                        ("2026-12-01", RIDGE, "qsos"): 2})
        self.store.raise_to({("2026-12-01", HUB, "qso_longest_seconds"): 8000})
        total = self.totals.range("2026-12-01", "2026-12-01")["total"]
        self.assertEqual([total[HUB][metric] for metric in ("qsos", "nets", "qso_seconds", "qso_longest_seconds")],
                         [3, 0, 9000, 8000])
        self.assertEqual((total[RIDGE]["qsos"], total[RIDGE]["nets"]), (2, 0))

    def test_nets_are_read_in_one_pass_over_an_index_that_covers_it(self):
        # Bounded work on public endpoints: logged-out /api/totals, /api/stats and the startup data read nets this way.
        self.send(*net(at("2026-12-08T12:00:00"), 31))
        statements = []
        self.store._db.set_trace_callback(statements.append)
        try:
            self.totals.range("2026-12-01", "2026-12-09")
        finally:
            self.store._db.set_trace_callback(None)
        reads = [sql for sql in statements if "qso_lengths" in sql]
        self.assertEqual(len(reads), 1, reads)
        plan = " ".join(row[3] for row in self.store._db.execute(f"EXPLAIN QUERY PLAN {reads[0]}"))
        self.assertIn("COVERING INDEX", plan)
        self.assertNotIn("TEMP B-TREE", plan)


class RebuildTests(QsoCase):
    """A restart recounts today's nets from Last heard with the QSOs, without counting any twice."""

    def setUp(self):
        super().setUp()
        self.history = HistoryStore(Path(self.tmp.name) / "history.db")

    def tearDown(self):
        self.history.close()
        super().tearDown()

    def stored(self, items):
        for item in items:
            node = item["node"]
            for owner, source in ((node, "local"), (HUB, node)):
                self.history.add(Keyup(node=owner, source=source, desc="", started=item["started"],
                                       ended=item["ended"]))
        return items

    def restart(self, now):
        self.totals = self.make()
        self.totals.rebuild(self.history, now)

    def test_a_restart_keeps_todays_nets(self):
        noon = at("2026-12-09T12:00:00")
        self.send(*self.stored(net(noon, 31)))
        self.restart(noon + 7200)
        now = noon + 7200
        self.assertEqual((self.on(now, HUB), self.on(now, HUB, "nets"), self.on(now, RIDGE, "nets")), (0, 1, 1))

    def test_a_restart_during_a_net_carries_on_with_it(self):
        noon = at("2026-12-09T12:00:00")
        items = net(noon, 40)
        self.send(*self.stored(items[:4]))
        self.restart(items[3]["ended"] + 10)
        self.send(*self.stored(items[4:]))
        now = noon + 7200
        self.assertEqual((self.on(now, HUB), self.on(now, HUB, "nets"), self.on(now, HUB, "net_seconds")),
                         (0, 1, 40 * 60))


class SettingsTests(unittest.TestCase):
    def load(self, history):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text(f"[server]\ndemo = yes\n[history]\n{history}\n")
            return load_settings(path)

    def test_thirty_minutes_make_a_net_unless_set(self):
        self.assertEqual(Settings().net_minutes, 30.0)
        self.assertEqual(self.load("enabled = yes").net_minutes, 30.0)
        self.assertEqual(self.load("net_minutes = 45").net_minutes, 45.0)
        self.assertEqual(self.load("net_minutes = 0.5").net_minutes, 0.5)

    def test_an_unusable_net_minutes_keeps_the_default(self):
        for value in ("0", "-5", "nan", "inf", "long"):
            with self.assertLogs("smelite", "WARNING") as logs:
                self.assertEqual(self.load(f"net_minutes = {value}").net_minutes, 30.0, value)
            self.assertIn("using 30 min", logs.output[0])


class EngineTests(unittest.TestCase):
    """The engine tells nets apart by the setting, and only sites with hubs hear of them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TotalsStore(Path(self.tmp.name) / "totals.db")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def engine(self, settings):
        return Engine(settings, auth=None, directory=None, history=None, totals=self.store)

    def test_net_minutes_comes_from_the_setting(self):
        noon = at("2026-12-09T12:00:00")
        daily = self.engine(network_settings(net_minutes=5)).daily
        daily.count([], net(noon, 6, repeaters=(RIDGE,)))
        today = daily.today(noon + 3600)
        self.assertEqual((today["nodes"][HUB]["nets"], today["nodes"][RIDGE]["nets"]), (1, 1))
        self.assertEqual(today["net_minutes"], 5)

    def test_sites_without_roles_get_no_net_figures(self):
        today = self.engine(stock_settings()).daily.today(at("2026-12-09T12:00:00"))
        self.assertNotIn("net_minutes", today)
        for node in ("1998", "1999"):
            self.assertEqual(sorted(today["nodes"][node]), ["kerchunks", "keyups", "talk_seconds", "tx_seconds"])

    def test_repeaters_without_hubs_get_no_net_figures(self):
        settings = network_settings()
        settings.nodes = settings.nodes[1:]  # only the repeater
        today = self.engine(settings).daily.today(at("2026-12-09T12:00:00"))
        self.assertNotIn("net_minutes", today)
        self.assertNotIn("nets", today["nodes"][RIDGE])


class StatsPageTests(StatsApiCase):
    """The Stats page's data counts nets apart from QSOs, for hubs and repeaters, by day."""

    async def test_nets_per_hub_and_repeater_by_day(self):
        # This Monday a net and a QSO, Tuesday a QSO (the page's week runs to Thursday 10 December).
        for day, minutes in (("2026-12-07", 31), ("2026-12-07", 2), ("2026-12-08", 3)):
            hour = "08" if minutes > 20 else "10"
            self.engine.daily.count([], net(at(f"{day}T{hour}:00:00"), minutes, repeaters=(RIDGE,)))
        body = await self.get("period=week")
        current = body["current"]
        self.assertEqual([period["nodes"][HUB]["nets"] for period in current["periods"]], [1, 0, 0, 0])
        self.assertEqual([period["nodes"][HUB]["qsos"] for period in current["periods"]], [1, 1, 0, 0])
        self.assertEqual((current["total"][RIDGE]["qsos"], current["total"][RIDGE]["nets"]), (2, 1))
        self.assertEqual((current["total"][HUB]["net_seconds"], current["total"][HUB]["qso_seconds"]), (31 * 60, 300))
        self.assertEqual(body["net_minutes"], 30)


class StockStatsPageTests(StatsApiCase):
    make_settings = staticmethod(stats_stock_settings)

    async def test_a_site_without_roles_gets_no_nets(self):
        self.engine.settings.stats_page = "yes"
        self.engine.daily.count([], net(at("2026-12-08T08:00:00"), 31, repeaters=("1999",)))
        body = await self.get("period=week")
        self.assertNotIn("net_minutes", body)
        for node in ("1998", "1999"):
            self.assertNotIn("nets", body["current"]["total"][node])
            self.assertNotIn("qsos", body["current"]["total"][node])


if __name__ == "__main__":
    unittest.main()
