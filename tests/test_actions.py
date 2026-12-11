import csv
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.actions import ActionLog
from smelite.ami import AmiError
from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import NodeConfig, Settings
from smelite.monitor import Engine
from smelite.server import access_post, actions_csv, actions_list, command, forwarded, guard, login

# actions.db as 0.2.24 and earlier created it, before results.
OLD_SCHEMA = """
CREATE TABLE actions (
    id INTEGER PRIMARY KEY, at REAL NOT NULL, user TEXT NOT NULL, peer TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL, node TEXT NOT NULL DEFAULT '', target TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT ''
);
"""


class ActionLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = ActionLog(Path(self.tmp.name) / "actions.db", keep_days=30)

    def tearDown(self):
        self.log.close()
        self.tmp.cleanup()

    def test_newest_first_with_paging(self):
        for n in range(5):
            self.log.add("op", "connect", node="546051", target=str(2000 + n), now=1000.0 + n)
        rows = self.log.recent(2)
        self.assertEqual([row["target"] for row in rows], ["2004", "2003"])
        older = self.log.recent(10, before=rows[-1]["at"])
        self.assertEqual([row["target"] for row in older], ["2002", "2001", "2000"])

    def test_paging_with_close_and_equal_times_loses_nothing(self):
        for n in range(450):
            self.log.add("op", "connect", target=str(n), now=1000.0 + (n // 3) * 0.04)
        seen, before, before_id = [], None, None
        while True:
            page = self.log.recent(200, before, before_id)
            if not page:
                break
            seen += [row["target"] for row in page]
            before, before_id = page[-1]["at"], page[-1]["id"]
        self.assertEqual(sorted(seen, key=int), [str(n) for n in range(450)])
        self.assertEqual(len(seen), len(set(seen)))

    def test_long_and_multiline_text_is_clipped(self):
        self.log.add("op", "speak", detail="line one\nline two " + "x" * 400, now=1000.0)
        (row,) = self.log.recent()
        self.assertNotIn("\n", row["detail"])
        self.assertLessEqual(len(row["detail"]), 200)

    def test_each_entry_has_a_result(self):
        self.log.add("op", "connect", now=1000.0)
        self.log.add("op", "connect", result="refused", now=1001.0)
        self.log.add("op", "connect", result="failed", now=1002.0)
        self.log.add("op", "connect", result="nonsense", now=1003.0)
        self.assertEqual([row["result"] for row in self.log.recent()], ["failed", "failed", "refused", "done"])

    def test_old_file_gains_results_and_failed_logins_are_marked(self):
        path = Path(self.tmp.name) / "old.db"
        db = sqlite3.connect(path)
        db.executescript(OLD_SCHEMA)
        db.execute("INSERT INTO actions (at, user, action) VALUES (1000, 'owner', 'login failed')")
        db.execute("INSERT INTO actions (at, user, action) VALUES (1001, 'owner', 'log in')")
        db.commit()
        db.close()
        old = ActionLog(path)
        self.addCleanup(old.close)
        self.assertEqual([(row["action"], row["result"]) for row in old.recent()],
                         [("log in", "done"), ("login failed", "failed")])
        old._init()
        self.assertEqual(len(old.recent()), 2)

    def test_restoring_an_old_backup_brings_the_schema_up_to_date(self):
        path = Path(self.tmp.name) / "backup.db"
        db = sqlite3.connect(path)
        db.executescript(OLD_SCHEMA)
        db.execute("INSERT INTO actions (at, user, action) VALUES (1000, 'owner', 'login failed')")
        db.commit()
        db.close()
        self.log.add("op", "connect", now=900.0)
        self.log.restore_from(path)
        self.assertEqual([(row["action"], row["result"]) for row in self.log.recent()], [("login failed", "failed")])
        self.log.add("op", "connect", result="refused", now=2000.0)
        self.assertEqual(self.log.recent(1)[0]["result"], "refused")

    def fill(self):
        self.log.add("ada", "log in", peer="10.0.0.5", now=1000.0)
        self.log.add("op", "connect", node="1998", target="2000", now=2000.0)
        self.log.add("op", "connect", node="1999", target="2000", result="refused", detail="not allowed on this node", now=3000.0)
        self.log.add("ada", "speak", node="1998", detail="Net at 100% tonight_", now=4000.0)
        self.log.add("op", "disconnect", node="1998", target="2000", result="failed", now=5000.0)

    def targets(self, **filters):
        return [(row["user"], row["action"], row["at"]) for row in self.log.recent(**filters)]

    def test_filters_combine(self):
        self.fill()
        self.assertEqual(self.targets(user="op", node="1998"),
                         [("op", "disconnect", 5000.0), ("op", "connect", 2000.0)])
        self.assertEqual(self.targets(action="connect", result="refused"), [("op", "connect", 3000.0)])
        self.assertEqual(self.targets(since=3000.0), [("op", "disconnect", 5000.0), ("ada", "speak", 4000.0),
                                                      ("op", "connect", 3000.0)])
        self.assertEqual(self.targets(user="nobody"), [])

    def test_search_matches_every_word_anywhere(self):
        self.fill()
        self.assertEqual(self.targets(query="10.0.0.5"), [("ada", "log in", 1000.0)])
        self.assertEqual(self.targets(query="OP 1999"), [("op", "connect", 3000.0)])
        self.assertEqual(self.targets(query="allowed op"), [("op", "connect", 3000.0)])

    def test_search_wildcards_are_literal(self):
        self.fill()
        self.assertEqual(self.targets(query="100%"), [("ada", "speak", 4000.0)])
        self.assertEqual(self.targets(query="%"), [("ada", "speak", 4000.0)])
        self.assertEqual(self.targets(query="_"), [("ada", "speak", 4000.0)])

    def test_paging_keeps_the_filters(self):
        for n in range(5):
            self.log.add("op", "connect", now=1000.0 + n)
            self.log.add("ada", "connect", now=1000.0 + n)
        page = self.log.recent(2, user="op")
        older = self.log.recent(10, page[-1]["at"], page[-1]["id"], user="op")
        self.assertEqual([row["at"] for row in page + older], [1004.0, 1003.0, 1002.0, 1001.0, 1000.0])
        self.assertEqual({row["user"] for row in older}, {"op"})

    def test_choices_list_what_is_in_the_range(self):
        self.fill()
        self.assertEqual(self.log.choices(), {
            "users": ["ada", "op"], "actions": ["connect", "disconnect", "log in", "speak"], "nodes": ["1998", "1999"],
        })
        self.assertEqual(self.log.choices(since=4500.0), {"users": ["op"], "actions": ["disconnect"], "nodes": ["1998"]})

    def test_export_has_every_matching_row_newest_first(self):
        for n in range(1500):
            self.log.add("op", "connect", now=1000.0 + n)
        self.log.add("ada", "speak", now=9000.0)
        rows = list(self.log.export(user="op"))
        self.assertEqual(len(rows), 1500)
        self.assertEqual((rows[0]["at"], rows[-1]["at"]), (2499.0, 1000.0))

    def test_old_entries_are_pruned(self):
        day = 86400
        self.log.add("op", "connect", now=1000.0)
        self.log.add("op", "disconnect", now=1000.0 + 31 * day)
        self.assertEqual([row["action"] for row in self.log.recent()], ["disconnect"])


class LoginLogTests(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        self.recorded = []
        auth = AuthStore(data / "smelite.db")
        auth.create_user("owner", "long-password", "admin")
        self.engine = SimpleNamespace(
            auth=auth,
            login_failures={},
            record=lambda user, action, **fields: self.recorded.append((user, action, fields.get("detail", ""))),
        )
        app = web.Application()
        app["engine"] = self.engine
        app.router.add_post("/api/login", login)

        @web.middleware
        async def no_user(request, handler):
            request["user"] = None
            return await handler(request)

        app.middlewares.append(no_user)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.engine.auth.close()
        self.tmp.cleanup()

    async def test_logins_are_logged_with_the_name_as_typed(self):
        await self.client.post("/api/login", json={"username": "owner", "password": "wrong-password"})
        await self.client.post("/api/login", json={"username": "no-such-user", "password": "x"})
        await self.client.post("/api/login", json={"username": "owner", "password": "long-password"})
        self.assertEqual(self.recorded, [
            ("owner", "login failed", ""),
            ("no-such-user", "login failed", "unknown username"),
            ("owner", "log in", ""),
        ])


class IPv6LoginLogTests(AioHTTPTestCase):
    """Logins limited per IPv6 /64 still log each client's full address (arakasi1/sm-elite#64)."""

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = Settings(demo=True, data_dir=data)
        settings.nodes = [NodeConfig(node="1998", host="demo", port=0, user="demo", password="")]
        auth = AuthStore(data / "smelite.db")
        auth.create_user("op", "long-password", "operator")
        self.log = ActionLog(data / "actions.db")
        self.engine = Engine(settings, auth, NodeDirectory(data / "astdb.txt", data / "asdb.txt", "", 15), None, self.log, None)
        app = web.Application(middlewares=[forwarded, guard])
        app["engine"] = self.engine
        app.router.add_post("/api/login", login)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        await self.engine.close()
        self.engine.auth.close()
        self.tmp.cleanup()

    async def test_failures_and_the_lockout_keep_the_full_address(self):
        addresses = [f"2001:db8:1:2::{index + 1:x}" for index in range(9)]
        for address in addresses:
            await self.client.post(
                "/api/login", json={"username": "op", "password": "wrong-password"}, headers={"X-Forwarded-For": address},
            )
        rows = [(row["action"], row["peer"]) for row in reversed(self.log.recent())]
        self.assertEqual(rows, [("login failed", address) for address in addresses[:8]] + [
            ("login locked out", addresses[8]),
        ])


class AuditHttpTests(AioHTTPTestCase):
    """The real guard, action log and session cookies around a demo engine."""

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = Settings(demo=True, data_dir=data)
        settings.nodes = [NodeConfig(node=node, host="demo", port=0, user="demo", password="") for node in ("1998", "1999")]
        auth = AuthStore(data / "smelite.db")
        auth.create_user("ada", "long-password", "admin")
        auth.create_user("op", "long-password", "operator", ["1998"])
        auth.create_user("vic", "long-password", "viewer")
        self.log = ActionLog(data / "actions.db")
        directory = NodeDirectory(data / "astdb.txt", data / "asdb.txt", "", 15)
        self.engine = Engine(settings, auth, directory, None, self.log, None)
        self.tokens = {name: auth.create_session(auth.get_user(name)) for name in ("ada", "op", "vic")}
        app = web.Application(middlewares=[guard])
        app["engine"] = self.engine
        app.router.add_post("/api/login", login)
        app.router.add_post("/api/command", command)
        app.router.add_post("/api/access", access_post)
        app.router.add_get("/api/actions", actions_list)
        app.router.add_get("/api/actions.csv", actions_csv)

        async def gzip_blob(_request):
            return web.Response(body=b"\x1f\x8b\x08\x00\xff", content_type="application/gzip")

        app.router.add_post("/api/blob", gzip_blob)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        await self.engine.close()
        self.engine.auth.close()
        self.tmp.cleanup()

    def as_user(self, name):
        return {"Cookie": f"smelite={self.tokens[name]}"} if name else {}

    def entries(self):
        return [(row["user"], row["action"], row["node"], row["result"]) for row in reversed(self.log.recent())]

    async def test_failed_and_successful_logins_are_logged_with_the_address(self):
        await self.client.post("/api/login", json={"username": "op", "password": "wrong-password"})
        await self.client.post("/api/login", json={"username": "op", "password": "long-password"})
        self.assertEqual(self.entries(), [("op", "login failed", "", "failed"), ("op", "log in", "", "done")])
        self.assertTrue(all(row["peer"] for row in self.log.recent()))

    async def test_a_failed_login_keeps_the_typed_name(self):
        # With no role keys anywhere (this site), the name is kept as typed, known or not.
        response = await self.client.post("/api/login", json={"username": "nobody-here", "password": "x"})
        self.assertEqual(response.status, 401)
        (row,) = self.log.recent()
        self.assertEqual((row["user"], row["action"], row["result"]), ("nobody-here", "login failed", "failed"))
        self.assertTrue(row["peer"])
        self.assertEqual(row["detail"], "unknown username")
    async def test_a_typed_name_is_kept_only_up_to_the_longest_username(self):
        typed = "a-password-typed-in-the-wrong-box-" + "x" * 80
        await self.client.post("/api/login", json={"username": typed, "password": "x"})
        (row,) = self.log.recent()
        self.assertEqual(row["user"], typed[:32])

    async def test_unknown_typed_names_stay_out_of_the_user_choices(self):
        await self.client.post("/api/login", json={"username": "not-an-account", "password": "x"})
        await self.client.post("/api/login", json={"username": "op", "password": "wrong-password"})
        response = await self.client.get("/api/actions", headers=self.as_user("ada"))
        data = await response.json()
        self.assertEqual(data["choices"]["users"], ["op"])
        self.assertIn("not-an-account", [row["user"] for row in data["items"]])

    async def test_a_lockout_is_logged_once_with_the_address(self):
        statuses = []
        for _ in range(12):
            response = await self.client.post("/api/login", json={"username": "op", "password": "wrong-password"})
            statuses.append(response.status)
        self.assertEqual(statuses, [401] * 8 + [429] * 4)
        self.assertEqual(self.entries(), [("op", "login failed", "", "failed")] * 8 + [
            ("", "login locked out", "", "refused"),
        ])
        newest = self.log.recent()[0]
        self.assertTrue(newest["peer"])
        self.assertEqual(newest["detail"], "too many login attempts")

    async def test_a_later_lockout_is_logged_again(self):
        for _ in range(9):
            await self.client.post("/api/login", json={"username": "op", "password": "wrong-password"})
        # The oldest failure ages out, so one more attempt gets through and the address is locked out again.
        failures = self.engine.login_failures
        (peer,) = failures
        failures[peer][0] -= 3600
        for _ in range(3):
            await self.client.post("/api/login", json={"username": "op", "password": "wrong-password"})
        actions = [action for _user, action, _node, _result in self.entries()]
        self.assertEqual(actions, ["login failed"] * 8 + ["login locked out", "login failed", "login locked out"])

    async def test_a_done_action_is_logged_once(self):
        body = {"node": "1998", "action": "connect", "target": "2000"}
        response = await self.client.post("/api/command", json=body, headers=self.as_user("op"))
        self.assertEqual(response.status, 200)
        self.assertEqual(self.entries(), [("op", "connect", "1998", "done")])

    async def test_an_operator_outside_their_nodes_is_logged_as_refused(self):
        body = {"node": "1999", "action": "connect", "target": "2000"}
        response = await self.client.post("/api/command", json=body, headers=self.as_user("op"))
        self.assertEqual(response.status, 403)
        (row,) = self.log.recent()
        self.assertEqual((row["user"], row["action"], row["node"], row["target"], row["result"]),
                         ("op", "connect", "1999", "2000", "refused"))
        self.assertEqual(row["detail"], "not allowed on this node")

    async def test_a_raised_refusal_is_logged_with_the_same_action_name(self):
        body = {"node": "1999", "list": "deny", "action": "add", "target": "2000"}
        # Changing a list needs admin; the handler raises rather than returns.
        response = await self.client.post("/api/access", json=body, headers=self.as_user("op"))
        self.assertEqual(response.status, 401)
        await self.client.post("/api/access", json={**body, "node": "1998"}, headers=self.as_user("ada"))
        self.assertEqual(self.entries(), [("op", "deny list add", "1999", "refused"), ("ada", "deny list add", "1998", "done")])

    async def test_a_viewer_is_refused_and_logged(self):
        body = {"node": "1998", "action": "disconnect", "target": "2000"}
        response = await self.client.post("/api/command", json=body, headers=self.as_user("vic"))
        self.assertEqual(response.status, 401)
        self.assertEqual(self.entries(), [("vic", "disconnect", "1998", "refused")])

    async def test_bad_input_is_refused(self):
        body = {"node": "1998", "action": "connect", "target": "x;reboot"}
        response = await self.client.post("/api/command", json=body, headers=self.as_user("op"))
        self.assertEqual(response.status, 400)
        self.assertEqual(self.entries(), [("op", "connect", "1998", "refused")])

    async def test_binary_responses_pass_through(self):
        response = await self.client.post("/api/blob", json={}, headers=self.as_user("ada"))
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), b"\x1f\x8b\x08\x00\xff")

    async def test_anonymous_refusals_are_not_stored(self):
        body = {"node": "1998", "action": "connect", "target": "2000"}
        response = await self.client.post("/api/command", json=body)
        self.assertEqual(response.status, 401)
        self.assertEqual(self.entries(), [])

    async def test_an_asterisk_error_is_logged_as_failed(self):
        async def broken(command, local):
            raise AmiError("connection refused")

        self.engine.run_command = broken
        body = {"node": "1998", "action": "connect", "target": "2000"}
        response = await self.client.post("/api/command", json=body, headers=self.as_user("op"))
        self.assertEqual(response.status, 502)
        (row,) = self.log.recent()
        self.assertEqual((row["action"], row["result"]), ("connect", "failed"))
        self.assertIn("connection refused", row["detail"])

    async def test_a_command_asterisk_answers_with_an_error_is_logged_as_failed(self):
        async def rejected(command, local):
            return "Error: no such node"

        self.engine.run_command = rejected
        body = {"node": "1998", "action": "connect", "target": "2000"}
        response = await self.client.post("/api/command", json=body, headers=self.as_user("op"))
        self.assertEqual(response.status, 200)
        self.assertEqual(self.entries(), [("op", "connect", "1998", "failed")])
        self.assertIn("no such node", self.log.recent()[0]["detail"])

    def fill(self):
        self.log.add("ada", "log in", peer="10.0.0.5")
        self.log.add("op", "connect", node="1998", target="2000")
        self.log.add("op", "connect", node="1999", target="2000", result="refused", detail="not allowed on this node")
        self.log.add("op", "speak", node="1998", detail="=HYPERLINK(\"http://x\")")
        self.log.add("op", "connect", node="1998", target="2001", now=1000.0)

    async def test_admins_filter_and_search(self):
        self.fill()
        response = await self.client.get("/api/actions?user=op&action=connect&hours=1", headers=self.as_user("ada"))
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual([(row["node"], row["result"]) for row in data["items"]], [("1999", "refused"), ("1998", "done")])
        self.assertEqual(data["choices"]["users"], ["ada", "op"])
        self.assertEqual(data["choices"]["nodes"], ["1998", "1999"])
        data = await (await self.client.get("/api/actions?result=refused", headers=self.as_user("ada"))).json()
        self.assertEqual([row["node"] for row in data["items"]], ["1999"])
        data = await (await self.client.get("/api/actions?node=1998&q=2001", headers=self.as_user("ada"))).json()
        self.assertEqual([row["at"] for row in data["items"]], [1000.0])
        data = await (await self.client.get("/api/actions?q=10.0.0.5", headers=self.as_user("ada"))).json()
        self.assertEqual([row["action"] for row in data["items"]], ["log in"])

    async def test_bad_filters_are_rejected(self):
        for query in ("hours=soon", "result=maybe", "hours=-1"):
            response = await self.client.get(f"/api/actions?{query}", headers=self.as_user("ada"))
            self.assertEqual(response.status, 400, query)

    async def test_csv_has_the_filtered_rows_and_defuses_formulas(self):
        self.fill()
        response = await self.client.get("/api/actions.csv?user=op&hours=1", headers=self.as_user("ada"))
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "text/csv")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        rows = list(csv.reader(io.StringIO(await response.text())))
        self.assertEqual(rows[0], ["time", "user", "action", "result", "node", "target", "detail", "from"])
        self.assertEqual([row[2] for row in rows[1:]], ["speak", "connect", "connect"])
        self.assertEqual(rows[1][6], "'=HYPERLINK(\"http://x\")")
        self.assertEqual(rows[2][3], "refused")

    async def test_non_admins_never_read_the_log(self):
        self.fill()
        for name in ("op", "vic", None):
            for path in ("/api/actions", "/api/actions.csv"):
                response = await self.client.get(path, headers=self.as_user(name))
                self.assertIn(response.status, (401, 403), (name, path))
                self.assertNotIn("10.0.0.5", await response.text())


if __name__ == "__main__":
    unittest.main()
