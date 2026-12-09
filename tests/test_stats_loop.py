"""Demo stats scan pacing and rotation, Retry-After bounds, and the stats gap setting."""

import asyncio
import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from types import SimpleNamespace

from smelite.config import STATS_MAX_GAP, Settings, load_settings
from unittest import mock

from smelite.monitor import RETRY_AFTER_MAX, Engine
from smelite.stats import STATS_MIN_GAP, Sample, StatsCache, StatsLimiter

FAVORITES = "".join(
    f'label[] = "Hub {node}"\ncmd[] = "rpt cmd %node% ilink 3 {node}"\n' for node in ("27339", "28404", "512511")
)


class DemoStatsLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_demo_scan_yields_and_rotates(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "favorites.ini").write_text("[general]\n" + FAVORITES)
            engine = Engine(Settings(demo=True, favorites_dir=Path(tmp)), auth=None, directory=None)
            engine.stats_limit.gap = 0.01
            ticks = 0
            published = []

            async def ticker():
                nonlocal ticks
                while True:
                    ticks += 1
                    await asyncio.sleep(0)

            async def publish(payload):
                published.append((payload["node"], ticks))
                # Stops a loop that never yields too, so a regression fails instead of hanging.
                if len(published) >= 6:
                    engine.stop.set()

            engine.hub.publish_stats = publish
            beat = asyncio.create_task(ticker())
            try:
                await asyncio.wait_for(engine._stats_loop(), 5)
            finally:
                beat.cancel()
        nodes = [node for node, _tick in published]
        self.assertEqual(set(nodes), {"27339", "28404", "512511"})
        self.assertEqual(nodes[:3], nodes[3:])
        self.assertGreater(published[-1][1], published[0][1])


class StaleFirstTests(unittest.TestCase):
    def test_wall_clock_step_back_does_not_pin_the_scan(self):
        cache = StatsCache()
        cache.observe(Sample(node="1", at=1000), 1000)
        cache.observe(Sample(node="2", at=10), 10)
        self.assertEqual(cache.stale_first(["2", "1", "3"]), ["3", "1", "2"])
        self.assertEqual(cache.get("2").updated, 10)


class RetryAfterTests(unittest.TestCase):
    def retry(self, value):
        response = SimpleNamespace(headers={"Retry-After": value} if value is not None else {})
        with self.assertLogs("smelite", "WARNING"):
            return Engine._retry_after(None, response)

    def test_seconds_are_capped(self):
        self.assertEqual(self.retry("30"), 30)
        self.assertEqual(self.retry("999999999"), RETRY_AFTER_MAX)

    def test_http_date_is_read(self):
        later = datetime.now(timezone.utc) + timedelta(seconds=120)
        self.assertAlmostEqual(self.retry(format_datetime(later, usegmt=True)), 120, delta=3)
        past = datetime.now(timezone.utc) - timedelta(seconds=120)
        self.assertEqual(self.retry(format_datetime(past, usegmt=True)), 0)

    def test_missing_or_garbage_uses_the_default(self):
        self.assertEqual(self.retry(None), 15)
        self.assertEqual(self.retry("soon"), 15)

    def test_unicode_digits_use_the_default(self):
        self.assertEqual(self.retry("\u00b2"), 15)

    def test_warning_names_a_clamped_or_unparseable_header(self):
        for raw in ("999999999", "soon", "\u00b2"):
            response = SimpleNamespace(headers={"Retry-After": raw})
            with self.assertLogs("smelite", "WARNING") as logs:
                Engine._retry_after(None, response)
            self.assertEqual(len(logs.records), 1)
            self.assertIn(raw, logs.output[0])


class BackoffBoundTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_finite_backoff_stays_within_the_cap(self):
        for bad in (float("inf"), float("nan"), 1e12):
            clock = [1000.0]
            slept = []

            async def sleep(delay):
                slept.append(delay)
                clock[0] += delay

            limiter = StatsLimiter()
            with mock.patch("smelite.stats.time.monotonic", lambda: clock[0]), mock.patch(
                "smelite.stats.asyncio.sleep", sleep
            ):
                await limiter.backoff(bad)
                await limiter.wait()
            self.assertTrue(math.isfinite(sum(slept)), bad)
            self.assertLessEqual(sum(slept), RETRY_AFTER_MAX, bad)


class StatsGapConfigTests(unittest.TestCase):
    def load(self, gap):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            stats = "" if gap is None else f"[stats]\nmin_gap_seconds = {gap}\n"
            path.write_text(f"[server]\ndata_dir = {tmp}/data\n" + stats)
            return load_settings(path).stats_gap

    def test_default_keeps_a_margin(self):
        self.assertEqual(self.load(None), 2.2)
        self.assertEqual(Settings().stats_gap, 2.2)

    def test_gap_is_clamped(self):
        self.assertEqual(self.load("0.5"), STATS_MIN_GAP)
        self.assertEqual(self.load("5"), 5.0)
        self.assertEqual(self.load("100000"), STATS_MAX_GAP)

    def test_gap_ceiling_and_in_range(self):
        self.assertEqual(self.load("1e12"), STATS_MAX_GAP)
        self.assertEqual(self.load("1.0"), STATS_MIN_GAP)
        self.assertEqual(self.load("7.5"), 7.5)

    def test_non_finite_gap_falls_back_to_default(self):
        for value in ("inf", "Infinity", "-inf", "nan"):
            with self.assertLogs("smelite", level="WARNING"):
                self.assertEqual(self.load(value), Settings().stats_gap, value)

    def test_non_numeric_gap_is_refused(self):
        with self.assertRaises(ValueError):
            self.load("abc")


class StatsLimiterGapTests(unittest.TestCase):
    def test_non_finite_gap_becomes_the_floor(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            self.assertEqual(StatsLimiter(gap=bad).gap, STATS_MIN_GAP, bad)

    def test_gap_is_clamped(self):
        self.assertEqual(StatsLimiter(gap=0.1).gap, STATS_MIN_GAP)
        self.assertEqual(StatsLimiter(gap=1e12).gap, STATS_MAX_GAP)
        self.assertEqual(StatsLimiter(gap=5.0).gap, 5.0)


if __name__ == "__main__":
    unittest.main()
