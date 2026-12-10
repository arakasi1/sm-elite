import asyncio
import tempfile
import unittest
from pathlib import Path

from smelite import sysinfo


class SysinfoTests(unittest.TestCase):
    def test_parse_database(self):
        raw = (
            "Output: /denylist/546050/1999      : added from SM-Elite\n"
            "/allowlist/546050/2000 : \n"
            "/546050/lastconnect : 27339\n"
            "3 results found.\n"
        ).replace("Output: ", "")
        rows = sysinfo.parse_database(raw)
        self.assertEqual(rows[0], {"key": "denylist/546050/1999", "value": "added from SM-Elite"})
        self.assertEqual(rows[1]["value"], "")
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(sysinfo.parse_database(raw, limit=2)), 2)

    def test_host_facts_shape(self):
        facts = sysinfo.host_facts()
        for key in ("hostname", "os", "kernel", "cpu", "cores", "load", "memory", "disks"):
            self.assertIn(key, facts)
        self.assertGreater(facts["memory"]["total"], 0)
        self.assertTrue(all(d["total"] >= d["used"] for d in facts["disks"]))

    def test_health_levels_turn_amber_then_red(self):
        calm = {"temp_c": 50.0, "load": ["0.40", "0.30", "0.20"], "cores": 4, "disk_pct": 40}
        self.assertEqual(sysinfo.health_levels(calm), {"temp": "ok", "load": "ok", "disk": "ok", "level": "ok"})
        # Amber from 65 °C, a 1-minute load of one per core, and 80% disk.
        warm = {"temp_c": 65.0, "load": ["4.00", "1.0", "1.0"], "cores": 4, "disk_pct": 80}
        self.assertEqual(sysinfo.health_levels(warm), {"temp": "warn", "load": "warn", "disk": "warn", "level": "warn"})
        # Red from 75 °C, two per core, and 90% disk; the pill takes the worst.
        self.assertEqual(sysinfo.health_levels({**calm, "temp_c": 75.0})["level"], "crit")
        self.assertEqual(sysinfo.health_levels({**calm, "load": ["8.00", "1", "1"]})["load"], "crit")
        self.assertEqual(sysinfo.health_levels({**calm, "disk_pct": 90}), {"temp": "ok", "load": "ok", "disk": "crit", "level": "crit"})
        self.assertEqual(sysinfo.health_levels({**calm, "temp_c": 64.9, "disk_pct": 79})["level"], "ok")

    def test_health_levels_skip_missing_figures(self):
        self.assertEqual(sysinfo.health_levels({"disk_pct": None}), {"level": "ok"})
        # An unknown core count counts as one core.
        self.assertEqual(sysinfo.health_levels({"load": ["1.5"], "cores": None}), {"load": "warn", "level": "warn"})

    def test_health_pill_facts_carry_uptime_and_levels(self):
        from smelite.server import _host_facts

        facts = _host_facts()
        self.assertGreater(facts["uptime"], 0)
        self.assertGreaterEqual(facts["cores"], 1)
        self.assertIn(facts["levels"]["level"], ("ok", "warn", "crit"))

    def test_services_with_no_names(self):
        self.assertEqual(asyncio.run(sysinfo.services([])), [])

    def test_cpu_temp_skips_gpu_hwmon(self):
        with tempfile.TemporaryDirectory() as tmp:
            hwmon = Path(tmp) / "hwmon"
            gpu = hwmon / "hwmon0"
            gpu.mkdir(parents=True)
            (gpu / "name").write_text("amdgpu")
            (gpu / "temp1_input").write_text("45000")
            cpu = hwmon / "hwmon1"
            cpu.mkdir()
            (cpu / "name").write_text("coretemp")
            (cpu / "temp1_input").write_text("80000")
            (cpu / "temp1_label").write_text("Package id 0")
            self.assertEqual(sysinfo.cpu_temp_c(hwmon_dir=hwmon, thermal_dir=Path(tmp) / "missing"), 80.0)

    def test_cpu_temp_skips_drivetemp_for_thermal_zone(self):
        with tempfile.TemporaryDirectory() as tmp:
            hwmon = Path(tmp) / "hwmon"
            drive = hwmon / "hwmon0"
            drive.mkdir(parents=True)
            (drive / "name").write_text("drivetemp")
            (drive / "temp1_input").write_text("35000")
            thermal = Path(tmp) / "thermal"
            zone = thermal / "thermal_zone0"
            zone.mkdir(parents=True)
            (zone / "temp").write_text("80000")
            self.assertEqual(sysinfo.cpu_temp_c(hwmon_dir=hwmon, thermal_dir=thermal), 80.0)

    def test_cpu_temp_falls_through_bad_thermal_zone0(self):
        with tempfile.TemporaryDirectory() as tmp:
            thermal = Path(tmp) / "thermal"
            bad = thermal / "thermal_zone0"
            bad.mkdir(parents=True)
            (bad / "temp").write_text("not-a-number")
            good = thermal / "thermal_zone1"
            good.mkdir()
            (good / "temp").write_text("72000")
            self.assertEqual(
                sysinfo.cpu_temp_c(hwmon_dir=Path(tmp) / "missing", thermal_dir=thermal),
                72.0,
            )


if __name__ == "__main__":
    unittest.main()
