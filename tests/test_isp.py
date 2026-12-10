"""ISP for connection sessions (fork feature) from an offline IP-to-ASN database, never an outside service."""

import configparser
import gzip
import http.client
import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import mmdb_writer

from smelite.isp import IspLookup

REPO = Path(__file__).resolve().parents[1]
DEBIAN = REPO / "debian"
UPDATER = REPO / "deploy" / "isp_update.py"
HAS_MAXMINDDB = importlib.util.find_spec("maxminddb") is not None

NETWORKS = {
    "203.0.113.0/24": {"autonomous_system_number": 64500, "autonomous_system_organization": "Example Telecom"},
    "2001:db8::/32": {"autonomous_system_number": 64501, "autonomous_system_organization": "Example Six"},
    "198.51.100.0/25": {"autonomous_system_number": 64502},
}


class FakeReader:
    """Stands in for maxminddb's reader where the package isn't installed."""

    def __init__(self, path, records):
        self.path = path
        self.records = records
        self.closed = False

    def get(self, ip):
        if ip not in self.records:
            if ":" not in ip and not ip.replace(".", "").isdigit():
                raise ValueError(f"'{ip}' does not appear to be an IPv4 or IPv6 address")
            return None
        return self.records[ip]

    def close(self):
        self.closed = True


class LookupCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "dbip-asn-lite.mmdb"

    def tearDown(self):
        self.tmp.cleanup()


@unittest.skipUnless(HAS_MAXMINDDB, "python3-maxminddb is not installed")
class FixtureDatabaseTests(LookupCase):
    """The real reader against a small database written by tests/mmdb_writer.py."""

    def test_lookup_names_the_network_owner(self):
        lookup = IspLookup(mmdb_writer.write(self.path, NETWORKS))
        self.assertTrue(lookup.available())
        self.assertEqual(lookup.lookup("203.0.113.9"), "Example Telecom")
        self.assertEqual(lookup.lookup("2001:db8::1"), "Example Six")
        # A network with no name gives its AS number.
        self.assertEqual(lookup.lookup("198.51.100.5"), "AS64502")

    def test_addresses_it_does_not_know_are_blank(self):
        lookup = IspLookup(mmdb_writer.write(self.path, NETWORKS))
        for ip in ("192.0.2.1", "198.51.100.200", "not an address", "", None):
            self.assertEqual(lookup.lookup(ip), "", ip)

    def test_a_damaged_file_is_blank(self):
        self.path.write_bytes(b"this is not a database")
        lookup = IspLookup(self.path)
        with self.assertLogs("smelite.isp", "WARNING"):
            self.assertFalse(lookup.available())
            self.assertEqual(lookup.lookup("203.0.113.9"), "")


class MissingTests(LookupCase):
    def test_a_missing_database_gives_a_blank_isp(self):
        lookup = IspLookup(self.path)
        self.assertFalse(lookup.available())
        self.assertEqual(lookup.lookup("203.0.113.9"), "")

    def test_no_path_gives_a_blank_isp(self):
        lookup = IspLookup(None)
        self.assertFalse(lookup.available())
        self.assertEqual(lookup.lookup("203.0.113.9"), "")

    def test_without_python3_maxminddb_the_isp_is_blank(self):
        mmdb_writer.write(self.path, NETWORKS)
        with mock.patch.dict(sys.modules, {"maxminddb": None}):
            lookup = IspLookup(self.path)
            with self.assertLogs("smelite.isp", "WARNING") as logs:
                self.assertFalse(lookup.available())
                self.assertEqual(lookup.lookup("203.0.113.9"), "")
                self.assertEqual(lookup.lookup("203.0.113.10"), "")
        # Said once, not for every session.
        self.assertEqual(len(logs.records), 1)
        self.assertIn("python3-maxminddb", logs.output[0])


class ReaderTests(LookupCase):
    """How the lookup uses the reader, with maxminddb replaced so these run without the package."""

    def setUp(self):
        super().setUp()
        self.opened = []
        self.records = {"203.0.113.9": {"autonomous_system_number": 64500, "autonomous_system_organization": "Example Telecom"}}

        def open_database(path):
            if Path(path).read_bytes() == b"bad":
                raise ValueError("Error opening database file. Is this a valid MaxMind DB file?")
            reader = FakeReader(path, dict(self.records))
            self.opened.append(reader)
            return reader

        module = types.ModuleType("maxminddb")
        module.open_database = open_database
        patcher = mock.patch.dict(sys.modules, {"maxminddb": module})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_database_is_opened_once(self):
        self.path.write_bytes(b"v1")
        lookup = IspLookup(self.path)
        self.assertEqual(lookup.lookup("203.0.113.9"), "Example Telecom")
        self.assertEqual(lookup.lookup("203.0.113.9"), "Example Telecom")
        self.assertEqual(len(self.opened), 1)

    def test_a_new_file_is_picked_up_without_a_restart(self):
        lookup = IspLookup(self.path)
        self.assertEqual(lookup.lookup("203.0.113.9"), "")
        self.path.write_bytes(b"v1")
        self.assertEqual(lookup.lookup("203.0.113.9"), "Example Telecom")
        # The monthly download replaces the file.
        self.records["203.0.113.9"] = {"autonomous_system_number": 64500, "autonomous_system_organization": "Renamed Telecom"}
        fresh = Path(self.tmp.name) / "fresh"
        fresh.write_bytes(b"v2, a little longer")
        os.replace(fresh, self.path)
        self.assertEqual(lookup.lookup("203.0.113.9"), "Renamed Telecom")
        self.assertTrue(self.opened[0].closed)
        self.path.unlink()
        self.assertEqual(lookup.lookup("203.0.113.9"), "")
        self.assertFalse(lookup.available())

    def test_errors_from_the_reader_give_a_blank_isp(self):
        self.path.write_bytes(b"v1")
        lookup = IspLookup(self.path)
        self.assertEqual(lookup.lookup("not an address"), "")
        self.assertEqual(lookup.lookup("192.0.2.1"), "")
        self.records["192.0.2.2"] = "not a record"
        self.assertEqual(IspLookup(self.path).lookup("192.0.2.2"), "")

    def test_a_file_the_reader_refuses_is_blank_and_said_once(self):
        self.path.write_bytes(b"bad")
        lookup = IspLookup(self.path)
        with self.assertLogs("smelite.isp", "WARNING") as logs:
            self.assertFalse(lookup.available())
            self.assertEqual(lookup.lookup("203.0.113.9"), "")
        self.assertEqual(len(logs.records), 1)


def load_updater():
    spec = importlib.util.spec_from_file_location("smelite_isp_update", UPDATER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UpdaterTests(LookupCase):
    """deploy/isp_update.py, run by the monthly timer; tested against local bytes, never the network."""

    def setUp(self):
        super().setUp()
        self.updater = load_updater()
        # What it prints is for the journal.
        for stream in ("stdout", "stderr"):
            patcher = mock.patch.object(sys, stream, io.StringIO())
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fresh = gzip.compress(mmdb_writer.write(Path(self.tmp.name) / "built.mmdb", NETWORKS).read_bytes())
        self.asked = []

    def fetcher(self, answers):
        def fetch(url):
            self.asked.append(url)
            answer = answers.get(url, OSError("HTTP Error 404: Not Found"))
            if isinstance(answer, Exception):
                raise answer
            return answer
        return fetch

    def url(self, month):
        return f"https://download.db-ip.com/free/dbip-asn-lite-{month}.mmdb.gz"

    def leftovers(self):
        return sorted(path.name for path in self.path.parent.iterdir() if path.name not in {"built.mmdb", self.path.name})

    def test_a_download_saves_this_months_file(self):
        fetch = self.fetcher({self.url("2026-12"): self.fresh})
        self.assertTrue(self.updater.update(self.path, fetch, date(2026, 12, 3)))
        self.assertEqual(self.path.read_bytes(), gzip.decompress(self.fresh))
        self.assertEqual(self.asked, [self.url("2026-12")])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.leftovers(), [])

    def test_last_months_file_is_used_until_this_months_is_out(self):
        fetch = self.fetcher({self.url("2026-12"): self.fresh})
        self.assertTrue(self.updater.update(self.path, fetch, date(2027, 1, 1)))
        self.assertEqual(self.asked, [self.url("2027-01"), self.url("2026-12")])

    def test_a_failed_download_keeps_the_old_file(self):
        self.path.write_bytes(b"last month's copy")
        self.assertFalse(self.updater.update(self.path, self.fetcher({}), date(2026, 12, 3)))
        self.assertEqual(self.path.read_bytes(), b"last month's copy")
        self.assertEqual(self.leftovers(), [])

    def test_a_damaged_download_keeps_the_old_file(self):
        self.path.write_bytes(b"last month's copy")
        for payload in (b"<html>maintenance</html>", gzip.compress(b"not a database"), self.fresh[:200]):
            fetch = self.fetcher({self.url("2026-12"): payload})
            self.assertFalse(self.updater.update(self.path, fetch, date(2026, 12, 3)))
            self.assertEqual(self.path.read_bytes(), b"last month's copy")
        self.assertEqual(self.leftovers(), [])

    def test_a_cut_off_or_corrupt_download_falls_back_to_last_month(self):
        corrupt = bytearray(self.fresh)
        corrupt[20:60] = b"\xff" * 40
        for failure in (http.client.IncompleteRead(b"partial"), bytes(corrupt)):
            fetch = self.fetcher({self.url("2026-12"): failure, self.url("2026-11"): self.fresh})
            self.assertTrue(self.updater.update(self.path, fetch, date(2026, 12, 3)))
            self.assertEqual(self.path.read_bytes(), gzip.decompress(self.fresh))
            self.path.unlink()

    def test_the_download_is_capped(self):
        self.updater.MAX_BYTES = 1000
        fetch = self.fetcher({self.url("2026-12"): gzip.compress(b"\0" * 5000 + mmdb_writer.METADATA_MARKER)})
        self.assertFalse(self.updater.update(self.path, fetch, date(2026, 12, 3)))
        self.assertFalse(self.path.exists())


class PackagingTests(unittest.TestCase):
    """The .deb depends on python3-maxminddb and ships the download timer disabled (it fetches from the internet)."""

    def test_maxminddb_is_a_dependency(self):
        control = (DEBIAN / "control").read_text(encoding="utf-8")
        depends = control.split("Package: sm-elite", 1)[1].split("Description:", 1)[0]
        self.assertIn("python3-maxminddb", depends)

    def test_the_timer_is_installed_but_not_enabled(self):
        rules = (DEBIAN / "rules").read_text(encoding="utf-8")
        self.assertIn("dh_installsystemd --name=sm-elite-isp-update --no-enable --no-start", rules)
        self.assertIn("deploy/isp_update.py usr/lib/sm-elite", (DEBIAN / "install").read_text(encoding="utf-8"))
        timer = configparser.ConfigParser(interpolation=None)
        timer.read(DEBIAN / "sm-elite.sm-elite-isp-update.timer")
        self.assertEqual(timer["Timer"]["Persistent"], "true")

    def test_the_download_runs_as_the_service_account(self):
        unit = configparser.ConfigParser(strict=False, interpolation=None)
        unit.optionxform = str
        unit.read(DEBIAN / "sm-elite.sm-elite-isp-update.service")
        service = unit["Service"]
        self.assertEqual((service["User"], service["Group"]), ("smelite", "smelite"))
        self.assertEqual(service["NoNewPrivileges"], "yes")
        self.assertEqual(service["ReadWritePaths"], "/var/lib/sm-elite")
        self.assertIn("/usr/lib/sm-elite/isp_update.py", service["ExecStart"])


if __name__ == "__main__":
    unittest.main()
