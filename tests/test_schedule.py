import asyncio
import tempfile
import unittest
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from smelite.actions import ActionLog
from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import NodeConfig, Settings
from smelite.monitor import Engine
from smelite.schedule import Job, ScheduleStore, days_label, due_minutes, validate

NODES = ["546051", "1999"]
COMMANDS = {"rpt cmd @ status 12", "rpt cmd @ ilink 3 %"}
SOUNDS = {"announcements/net-tonight"}


def job(**fields):
    base = {"node": "546051", "action": "connect", "at": "20:00", "days": [1], "owner": "op", "target": "27339"}
    base.update(fields)
    return Job(**base)


def check(item):
    return validate(item, nodes=NODES, commands=COMMANDS, sounds=SOUNDS)


class ValidateTests(unittest.TestCase):
    def test_link_actions_need_a_node_number(self):
        self.assertEqual(check(job()).target, "27339")
        for bad in ("", "abc", "546051"):
            with self.assertRaises(ValueError):
                check(job(target=bad))

    def test_unknown_node_time_or_days_are_refused(self):
        for fields in ({"node": "2000"}, {"at": "24:00"}, {"at": "8pm"}, {"days": []}, {"days": [7, True]}, {"action": "reboot"}):
            with self.assertRaises(ValueError, msg=fields):
                check(job(**fields))

    def test_fields_that_do_not_apply_are_cleared(self):
        played = check(job(action="play", sound="announcements/net-tonight", scope="links", permanent=True, template="x"))
        self.assertEqual((played.target, played.permanent, played.template, played.scope), ("", False, "", "links"))
        dropped = check(job(action="disconnect_all", sound="announcements/net-tonight"))
        self.assertEqual((dropped.target, dropped.sound), ("", ""))
        self.assertEqual(check(job(days=[3, 1, 3])).days, [1, 3])

    def test_sounds_and_commands_must_exist(self):
        with self.assertRaises(ValueError):
            check(job(action="play", sound="../../etc/passwd"))
        with self.assertRaises(ValueError):
            check(job(action="command", template="core restart now"))
        with self.assertRaises(ValueError):
            check(job(action="command", template="rpt cmd @ ilink 3 %", target=""))
        self.assertEqual(check(job(action="command", template="rpt cmd @ status 12")).target, "")

    def test_days_label(self):
        self.assertEqual(days_label(list(range(7))), "Every day")
        self.assertEqual(days_label([0, 1, 2, 3, 4]), "Weekdays")
        self.assertEqual(days_label([1, 3]), "Tue Thu")


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


def denver():
    try:
        return ZoneInfo("America/Denver")
    except ZoneInfoNotFoundError:
        raise unittest.SkipTest("no time zone data")


def ticks(zone, start, end, step=10):
    """Every minute the schedule loop would run between two UTC moments."""
    found, last, now = [], start, start
    while now < end:
        now += step
        found += due_minutes(last, now, zone)
        last = max(last, now)
    return found


class TimingTests(unittest.TestCase):
    def test_each_minute_is_due_once(self):
        self.assertEqual(due_minutes(utc(2026, 11, 10, 20, 0, 5), utc(2026, 11, 10, 20, 0, 15), timezone.utc), [])
        self.assertEqual(
            due_minutes(utc(2026, 11, 10, 19, 59, 55), utc(2026, 11, 10, 20, 0, 5), timezone.utc),
            [datetime(2026, 11, 10, 20, 0)],
        )

    def test_catch_up_is_limited(self):
        minutes = due_minutes(utc(2026, 11, 10, 18, 0), utc(2026, 11, 10, 20, 0, 30), timezone.utc)
        self.assertEqual(len(minutes), 5)
        self.assertEqual(minutes[-1], datetime(2026, 11, 10, 20, 0))

    def test_clock_going_back_finds_nothing(self):
        self.assertEqual(due_minutes(utc(2026, 11, 10, 20, 0, 30), utc(2026, 11, 10, 19, 58), timezone.utc), [])

    def test_fall_back_runs_the_repeated_hour_once(self):
        # 01:00-01:59 happens twice on 2026-11-01 in Denver.
        minutes = ticks(denver(), utc(2026, 11, 1, 6, 30), utc(2026, 11, 1, 9, 30))
        self.assertEqual(len(minutes), len(set(minutes)))
        self.assertEqual(minutes.count(datetime(2026, 11, 1, 1, 30)), 1)
        self.assertEqual(minutes[0], datetime(2026, 11, 1, 0, 31))
        self.assertEqual(minutes[-1], datetime(2026, 11, 1, 2, 30))
        self.assertEqual(len(minutes), 120)

    def test_spring_forward_runs_the_missing_hour_at_the_gap(self):
        # 02:00-02:59 never happens on 2026-03-08 in Denver.
        minutes = ticks(denver(), utc(2026, 3, 8, 8, 30), utc(2026, 3, 8, 9, 30))
        self.assertIn(datetime(2026, 3, 8, 2, 0), minutes)
        self.assertIn(datetime(2026, 3, 8, 2, 30), minutes)
        self.assertEqual(len(minutes), len(set(minutes)))
        self.assertEqual(minutes, sorted(minutes))
        self.assertEqual(len(minutes), 120)

    def test_runs_at_matches_day_and_time(self):
        tuesday_net = job(days=[1], at="20:00")
        self.assertTrue(tuesday_net.runs_at(datetime(2026, 11, 10, 20, 0)))
        self.assertFalse(tuesday_net.runs_at(datetime(2026, 11, 11, 20, 0)))
        self.assertFalse(tuesday_net.runs_at(datetime(2026, 11, 10, 20, 1)))
        tuesday_net.enabled = False
        self.assertFalse(tuesday_net.runs_at(datetime(2026, 11, 10, 20, 0)))

    def test_one_time_job_runs_on_its_date_only(self):
        once = check(job(date="2099-11-14", days=[1]))
        self.assertEqual(once.days, [])
        self.assertTrue(once.runs_at(datetime(2099, 11, 14, 20, 0)))
        self.assertFalse(once.runs_at(datetime(2099, 11, 21, 20, 0)))
        self.assertEqual(once.as_dict()["days_label"], "Once, Sat Nov 14, 2099")


class DateTests(unittest.TestCase):
    def test_dates_are_checked(self):
        today = date(2026, 11, 9)
        for bad in ("tomorrow", "2026-13-01", "2026-02-30", "2026-11-08"):
            with self.assertRaises(ValueError, msg=bad):
                validate(job(date=bad), nodes=NODES, commands=COMMANDS, sounds=SOUNDS, today=today)
        self.assertEqual(
            validate(job(date="2026-11-09"), nodes=NODES, commands=COMMANDS, sounds=SOUNDS, today=today).date,
            "2026-11-09",
        )


class StoreAndRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = Settings(demo=True, data_dir=data)
        settings.nodes = [NodeConfig(node="546051", host="demo", port=0, user="demo", password="")]
        self.auth = AuthStore(data / "smelite.db")
        self.auth.create_user("op", "long-password", "operator", ["546051"])
        self.store = ScheduleStore(data / "schedule.db")
        self.log = ActionLog(data / "actions.db")
        directory = NodeDirectory(data / "astdb.txt", data / "asdb.txt", "", 15)
        self.engine = Engine(settings, self.auth, directory, None, self.log, self.store)

    def tearDown(self):
        self.auth.close()
        self.store.close()
        self.log.close()
        self.tmp.cleanup()

    def test_store_round_trip(self):
        saved = self.store.add(check(job(note="  Tuesday   net ")))
        self.assertEqual(self.store.get(saved.id).note, "Tuesday net")
        self.store.set_enabled(saved.id, False)
        self.assertFalse(self.store.get(saved.id).enabled)
        self.store.finished(saved.id, 100.0, "ran")
        self.assertEqual(self.store.get(saved.id).last_result, "ran")
        self.store.delete(saved.id)
        self.assertEqual(self.store.jobs(), [])

    def test_job_runs_as_owner_and_is_logged(self):
        saved = self.store.add(check(job()))
        result = asyncio.run(self.engine.run_scheduled(saved))
        self.assertTrue(result.startswith("ran rpt cmd 546051 ilink 3 27339"), result)
        (entry,) = self.log.recent()
        self.assertEqual((entry["user"], entry["action"], entry["node"]), ("op", "scheduled connect", "546051"))
        self.assertEqual(entry["result"], "done")
        self.assertEqual(self.store.get(saved.id).last_result, result)

    def test_edit_keeps_history_and_turns_the_job_back_on(self):
        saved = self.store.add(check(job()))
        self.store.set_enabled(saved.id, False)
        self.store.finished(saved.id, 100.0, "ran")
        edited = check(job(target="2000", date="2099-01-02"))
        edited.id = saved.id
        self.store.update(edited)
        found = self.store.get(saved.id)
        self.assertEqual((found.target, found.date, found.days, found.enabled), ("2000", "2099-01-02", [], True))
        self.assertEqual((found.last_run, found.last_result), (100.0, "ran"))

    def test_one_time_job_turns_itself_off_after_running(self):
        once = self.store.add(check(job(date="2099-11-14")))
        weekly = self.store.add(check(job(days=[5])))
        asyncio.run(self.engine.run_due(datetime(2099, 11, 14, 20, 0)))
        self.assertFalse(self.store.get(once.id).enabled)
        self.assertTrue(self.store.get(weekly.id).enabled)
        self.assertTrue(self.store.get(weekly.id).last_result.startswith("ran"))

    def test_old_schedule_file_gains_the_date_column(self):
        path = Path(self.tmp.name) / "old.db"
        db = sqlite3.connect(path)
        db.execute(
            "CREATE TABLE jobs (id INTEGER PRIMARY KEY, node TEXT NOT NULL, action TEXT NOT NULL, at TEXT NOT NULL,"
            " days TEXT NOT NULL, owner TEXT NOT NULL, target TEXT NOT NULL DEFAULT '', permanent INTEGER NOT NULL DEFAULT 0,"
            " sound TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT 'local', template TEXT NOT NULL DEFAULT '',"
            " note TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, last_run REAL,"
            " last_result TEXT NOT NULL DEFAULT '')"
        )
        db.execute("INSERT INTO jobs (node, action, at, days, owner, target, created) VALUES ('546051', 'connect', '20:00', '1', 'op', '27339', 0)")
        db.commit()
        db.close()
        old = ScheduleStore(path)
        (found,) = old.jobs()
        self.assertEqual((found.date, found.days), ("", [1]))
        old.close()

    def test_job_stops_when_owner_loses_access(self):
        saved = self.store.add(check(job()))
        self.auth.delete_user("op")
        self.auth.create_user("op", "long-password", "operator", ["1999"])
        self.assertIn("may not control", asyncio.run(self.engine.run_scheduled(saved)))
        self.auth.delete_user("op")
        self.assertIn("was removed", asyncio.run(self.engine.run_scheduled(saved)))
        self.assertEqual([entry["result"] for entry in self.log.recent()], ["refused", "refused"])

    def test_a_job_asterisk_rejects_is_logged_as_failed(self):
        saved = self.store.add(check(job()))

        async def rejected(command, local):
            return "Error: no such node"

        self.engine.run_command = rejected
        self.assertTrue(asyncio.run(self.engine.run_scheduled(saved)).startswith("failed"))
        self.assertEqual(self.log.recent()[0]["result"], "failed")


if __name__ == "__main__":
    unittest.main()
