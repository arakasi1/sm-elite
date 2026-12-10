"""Advanced drawer (fork feature): with node roles, Disconnect all, DTMF, Monitor, Local monitor
and commands.ini commands are admin-only, from the control bar and the scheduler alike, and
Announce knows whether the root helper can save sounds."""

import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.actions import ActionLog
from smelite.astdb import NodeDirectory
from smelite.auth import AuthStore
from smelite.config import CommandTemplate, NodeConfig, NodeInfo, Settings
from smelite.monitor import Engine
from smelite.schedule import Job, ScheduleStore
from smelite.server import (command, guard, schedule_add, schedule_edit, schedule_get, schedule_run, schedule_update,
                            sounds_get)

HUB, EVENT_1, CANYON = "1993", "1994", "1992"
TIME = "rpt cmd @ status 12"


def node(number, role="", label=""):
    return NodeConfig(node=number, host="demo", port=0, user="demo", password="", label=label,
                      network=NodeInfo(role=role))


def network():
    return [node(HUB, "hub", "Hub"), node(EVENT_1, "hub", "Event 1"), node(CANYON, "repeater", "Canyon Point")]


def stock():
    return [node("1998"), node("1999")]


class CommandCase(AioHTTPTestCase):
    """/api/command and /api/sounds around a demo engine that records what it sends."""

    nodes = staticmethod(network)

    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        settings = Settings(demo=True, data_dir=data)
        settings.nodes = self.nodes()
        settings.commands = [CommandTemplate(TIME, "Say time")]
        self.ours = [item.node for item in settings.nodes]
        auth = AuthStore(data / "smelite.db")
        auth.create_user("ada", "long-password", "admin")
        auth.create_user("op", "long-password", "operator")
        self.log = ActionLog(data / "actions.db")
        self.store = ScheduleStore(data / "schedule.db")
        directory = NodeDirectory(data / "astdb.txt", data / "asdb.txt", "", 15)
        self.engine = Engine(settings, auth, directory, None, self.log, self.store)
        self.sent = []
        answer = self.engine.run_command

        async def recorded(text, local):
            self.sent.append((local, text))
            return await answer(text, local)

        self.engine.run_command = recorded
        self.tokens = {name: auth.create_session(auth.get_user(name)) for name in ("ada", "op")}
        app = web.Application(middlewares=[guard])
        app["engine"] = self.engine
        app.router.add_post("/api/command", command)
        app.router.add_get("/api/sounds", sounds_get)
        app.router.add_get("/api/schedule", schedule_get)
        app.router.add_post("/api/schedule", schedule_add)
        app.router.add_post("/api/schedule/{id}", schedule_update)
        app.router.add_put("/api/schedule/{id}", schedule_edit)
        app.router.add_post("/api/schedule/{id}/run", schedule_run)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        await self.engine.close()
        self.engine.auth.close()
        self.store.close()
        self.tmp.cleanup()

    async def post(self, user, **body):
        response = await self.client.post("/api/command", json=body, headers={"Cookie": f"smelite={self.tokens[user]}"})
        return response.status, await response.json()

    async def call(self, method, path, user, body=None):
        response = await self.client.request(method, path, json=body, headers={"Cookie": f"smelite={self.tokens[user]}"})
        return response.status, await response.json()

    def job(self, owner, action="disconnect_all", node_id=None):
        """A job already in the store, as one saved before roles were set would be."""
        return self.store.add(Job(node=node_id or self.ours[0], action=action, at="20:00", days=[1], owner=owner,
                                  target="2000" if action in {"connect", "monitor", "local_monitor"} else "",
                                  template=TIME if action == "command" else ""))

    def entries(self):
        return [(row["user"], row["action"], row["node"], row["result"]) for row in reversed(self.log.recent())]

    def helper(self, enabled, answers=True):
        async def check():
            self.checks += 1
            return answers

        self.checks = 0
        self.engine.admin.enabled = enabled
        self.engine.admin.check = check


class HubNetworkCommandTests(CommandCase):
    async def test_disconnect_all_is_refused_to_an_operator(self):
        status, data = await self.post("op", node=HUB, action="disconnect_all")
        self.assertEqual(status, 403)
        self.assertIn("admin", data["error"])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.entries(), [("op", "disconnect all", HUB, "refused")])

    async def test_dtmf_is_refused_to_an_operator(self):
        status, _ = await self.post("op", node=HUB, action="dtmf", digits="*73")
        self.assertEqual(status, 403)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.entries(), [("op", "dtmf", HUB, "refused")])

    async def test_disconnect_first_is_refused_to_an_operator(self):
        # It sends the same disconnect-all before linking.
        status, _ = await self.post("op", node=HUB, action="connect", target="1981", disconnect_first=True)
        self.assertEqual(status, 403)
        self.assertEqual(self.sent, [])

    async def test_monitor_local_monitor_and_commands_are_refused_to_an_operator(self):
        for body, label in (
            ({"action": "monitor", "target": "2000"}, "monitor"),
            ({"action": "local_monitor", "target": "2000"}, "local monitor"),
            ({"action": "custom", "template": TIME}, "command"),
        ):
            status, data = await self.post("op", node=HUB, **body)
            self.assertEqual(status, 403, body)
            self.assertIn("admin", data["error"])
            self.assertEqual(self.entries()[-1], ("op", label, HUB, "refused"))
        self.assertEqual(self.sent, [])

    async def test_an_admin_may_monitor_and_send_commands(self):
        for body in ({"action": "monitor", "target": "2000"}, {"action": "local_monitor", "target": "2000"},
                     {"action": "custom", "template": TIME}):
            status, data = await self.post("ada", node=HUB, **body)
            self.assertEqual(status, 200, data)
        self.assertEqual([text for _node, text in self.sent],
                         [f"rpt cmd {HUB} ilink 2 2000", f"rpt cmd {HUB} ilink 8 2000", f"rpt cmd {HUB} status 12"])

    async def test_an_operator_can_still_connect(self):
        status, data = await self.post("op", node=HUB, action="connect", target="2000")
        self.assertEqual((status, data["command"]), (200, f"rpt cmd {HUB} ilink 3 2000"))

    async def test_an_admin_may_disconnect_all_and_send_dtmf(self):
        status, _ = await self.post("ada", node=HUB, action="disconnect_all")
        self.assertEqual(status, 200)
        status, _ = await self.post("ada", node=HUB, action="dtmf", digits="*73")
        self.assertEqual(status, 200)
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 6"), (HUB, f"rpt fun {HUB} *73")])
        self.assertEqual([row[1] for row in self.entries()], ["disconnect all", "dtmf"])


class HubNetworkSoundsTests(CommandCase):
    """Saving and uploading go through the root helper, which a hub may run without."""

    async def sounds(self, user):
        response = await self.client.get("/api/sounds", headers={"Cookie": f"smelite={self.tokens[user]}"})
        self.assertEqual(response.status, 200)
        return await response.json()

    async def test_with_admin_tools_off_saving_and_uploading_are_unavailable(self):
        self.helper(False)
        info = await self.sounds("ada")
        self.assertEqual((info["helper"], info["can_save"], info["can_upload"]), (False, False, False))
        # Typed speech plays from a temp folder, without the helper.
        self.assertTrue(info["tts"])
        # No sudo attempt when the admin tools are off.
        self.assertEqual(self.checks, 0)

    async def test_a_helper_that_does_not_answer_is_unavailable(self):
        self.helper(True, answers=False)
        info = await self.sounds("ada")
        self.assertEqual((info["helper"], info["can_save"], info["can_upload"]), (False, False, False))

    async def test_a_working_helper_lets_admins_save_and_upload(self):
        self.helper(True)
        info = await self.sounds("ada")
        self.assertEqual((info["helper"], info["can_save"], info["can_upload"]), (True, True, True))

    async def test_operators_never_save_so_the_helper_is_not_asked(self):
        self.helper(True)
        info = await self.sounds("op")
        self.assertNotIn("helper", info)
        self.assertEqual((info["can_save"], info["can_upload"]), (False, False))
        self.assertEqual(self.checks, 0)


class StockSoundsTests(CommandCase):
    nodes = staticmethod(stock)

    async def test_the_payload_is_unchanged_and_the_helper_is_not_asked(self):
        self.helper(False)
        response = await self.client.get("/api/sounds", headers={"Cookie": f"smelite={self.tokens['ada']}"})
        info = await response.json()
        self.assertEqual(set(info), {"tts", "voices", "library", "max_chars", "can_save", "can_upload", "max_upload_mb"})
        self.assertEqual((info["can_save"], info["can_upload"]), (True, True))
        self.assertEqual(self.checks, 0)


class HubNetworkScheduleTests(CommandCase):
    """The scheduler sends the same commands, so the same rule holds there."""

    body = {"node": HUB, "action": "disconnect_all", "at": "20:00", "days": [1]}

    async def test_an_operator_cannot_schedule_disconnect_all(self):
        status, data = await self.call("POST", "/api/schedule", "op", self.body)
        self.assertEqual(status, 403)
        self.assertIn("admin", data["error"])
        self.assertEqual(self.store.jobs(), [])

    async def test_an_operator_cannot_edit_a_job_into_disconnect_all(self):
        saved = self.job("op", "connect")
        status, _ = await self.call("PUT", f"/api/schedule/{saved.id}", "op", self.body)
        self.assertEqual(status, 403)
        self.assertEqual(self.store.get(saved.id).action, "connect")

    async def test_an_operator_cannot_run_an_admins_disconnect_all_now(self):
        saved = self.job("ada")
        status, _ = await self.call("POST", f"/api/schedule/{saved.id}/run", "op")
        self.assertEqual(status, 403)
        self.assertEqual(self.sent, [])

    async def test_an_operator_cannot_resume_or_pause_an_admins_disconnect_all(self):
        # A resumed job runs as its owner, so this would let an operator run it as the admin.
        saved = self.job("ada")
        self.store.set_enabled(saved.id, False)
        status, data = await self.call("POST", f"/api/schedule/{saved.id}", "op", {"enabled": True})
        self.assertEqual(status, 403)
        self.assertIn("admin", data["error"])
        self.assertFalse(self.store.get(saved.id).enabled)
        other = self.job("ada", "monitor")
        status, _ = await self.call("POST", f"/api/schedule/{other.id}", "op", {"enabled": False})
        self.assertEqual(status, 403)
        self.assertTrue(self.store.get(other.id).enabled)
        self.assertEqual([(user, action, result) for user, action, _, result in self.entries()],
                         [("op", "resume schedule", "refused"), ("op", "pause schedule", "refused")])

    async def test_an_admin_resumes_and_pauses_disconnect_all(self):
        saved = self.job("ada")
        self.store.set_enabled(saved.id, False)
        status, data = await self.call("POST", f"/api/schedule/{saved.id}", "ada", {"enabled": True})
        self.assertEqual(status, 200, data)
        self.assertTrue(self.store.get(saved.id).enabled)
        status, _ = await self.call("POST", f"/api/schedule/{saved.id}", "ada", {"enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(self.store.get(saved.id).enabled)

    async def test_an_operator_still_pauses_and_resumes_a_connect(self):
        saved = self.job("ada", "connect")
        status, _ = await self.call("POST", f"/api/schedule/{saved.id}", "op", {"enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(self.store.get(saved.id).enabled)
        status, _ = await self.call("POST", f"/api/schedule/{saved.id}", "op", {"enabled": True})
        self.assertEqual(status, 200)
        self.assertTrue(self.store.get(saved.id).enabled)

    async def test_an_operators_old_disconnect_all_job_is_skipped_when_it_runs(self):
        saved = self.job("op")
        result = await self.engine.run_scheduled(saved)
        self.assertTrue(result.startswith("skipped"), result)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.entries(), [("op", "scheduled disconnect all", HUB, "refused")])

    async def test_an_operator_cannot_schedule_monitor_local_monitor_or_a_command(self):
        for extra in ({"action": "monitor", "target": "2000"}, {"action": "local_monitor", "target": "2000"},
                      {"action": "command", "template": TIME}):
            status, data = await self.call("POST", "/api/schedule", "op", {**self.body, **extra})
            self.assertEqual(status, 403, extra)
            self.assertIn("admin", data["error"])
        self.assertEqual(self.store.jobs(), [])
        saved = self.job("op", "connect")
        status, _ = await self.call("PUT", f"/api/schedule/{saved.id}", "op", {**self.body, "action": "monitor", "target": "2000"})
        self.assertEqual(status, 403)
        self.assertEqual(self.store.get(saved.id).action, "connect")

    async def test_an_operator_cannot_run_an_admins_monitor_or_command_now(self):
        for action in ("monitor", "local_monitor", "command"):
            saved = self.job("ada", action)
            status, _ = await self.call("POST", f"/api/schedule/{saved.id}/run", "op")
            self.assertEqual(status, 403, action)
        self.assertEqual(self.sent, [])

    async def test_an_operators_old_monitor_and_command_jobs_are_skipped_when_they_run(self):
        for action in ("monitor", "local_monitor", "command"):
            result = await self.engine.run_scheduled(self.job("op", action))
            self.assertTrue(result.startswith("skipped"), (action, result))
        self.assertEqual(self.sent, [])

    async def test_an_admin_schedules_and_runs_a_monitor_and_a_command(self):
        for extra in ({"action": "monitor", "target": "2000"}, {"action": "command", "template": TIME}):
            status, data = await self.call("POST", "/api/schedule", "ada", {**self.body, **extra})
            self.assertEqual(status, 200, data)
            status, _ = await self.call("POST", f"/api/schedule/{data['job']['id']}/run", "ada")
            self.assertEqual(status, 200)
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 2 2000"), (HUB, f"rpt cmd {HUB} status 12")])

    async def test_the_form_offers_the_advanced_actions_to_admins_only(self):
        advanced = {"disconnect_all", "monitor", "local_monitor", "command"}
        _, info = await self.call("GET", "/api/schedule", "op")
        self.assertEqual(advanced & {item["id"] for item in info["actions"]}, set())
        self.assertIn("connect", [item["id"] for item in info["actions"]])
        _, info = await self.call("GET", "/api/schedule", "ada")
        self.assertLessEqual(advanced, {item["id"] for item in info["actions"]})

    async def test_an_admin_schedules_and_runs_disconnect_all(self):
        status, data = await self.call("POST", "/api/schedule", "ada", self.body)
        self.assertEqual(status, 200)
        status, data = await self.call("POST", f"/api/schedule/{data['job']['id']}/run", "ada")
        self.assertEqual(status, 200)
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 6")])

    async def test_an_operator_still_schedules_and_runs_a_connect(self):
        status, data = await self.call("POST", "/api/schedule", "op", {**self.body, "action": "connect", "target": "2000"})
        self.assertEqual(status, 200)
        status, _ = await self.call("POST", f"/api/schedule/{data['job']['id']}/run", "op")
        self.assertEqual(status, 200)
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 3 2000")])


class StockScheduleTests(CommandCase):
    """No roles: operators schedule and run Disconnect all as they always have."""

    nodes = staticmethod(stock)

    async def test_an_operator_schedules_and_runs_disconnect_all(self):
        _, info = await self.call("GET", "/api/schedule", "op")
        self.assertIn("disconnect_all", [item["id"] for item in info["actions"]])
        body = {"node": "1998", "action": "disconnect_all", "at": "20:00", "days": [1]}
        status, data = await self.call("POST", "/api/schedule", "op", body)
        self.assertEqual(status, 200)
        status, _ = await self.call("POST", f"/api/schedule/{data['job']['id']}/run", "op")
        self.assertEqual(status, 200)
        result = await self.engine.run_scheduled(self.job("op"))
        self.assertTrue(result.startswith("ran"), result)
        self.assertEqual(self.sent, [("1998", "rpt cmd 1998 ilink 6")] * 2)

    async def test_an_operator_pauses_and_resumes_an_admins_disconnect_all(self):
        saved = self.job("ada", node_id="1998")
        status, _ = await self.call("POST", f"/api/schedule/{saved.id}", "op", {"enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(self.store.get(saved.id).enabled)
        status, _ = await self.call("POST", f"/api/schedule/{saved.id}", "op", {"enabled": True})
        self.assertEqual(status, 200)
        self.assertTrue(self.store.get(saved.id).enabled)


class StockCommandTests(CommandCase):
    """No roles: the control bar offers all of it to operators, as it always has."""

    nodes = staticmethod(stock)

    async def test_an_operator_may_disconnect_all_and_send_dtmf(self):
        status, _ = await self.post("op", node="1998", action="disconnect_all")
        self.assertEqual(status, 200)
        status, _ = await self.post("op", node="1998", action="dtmf", digits="*73")
        self.assertEqual(status, 200)
        status, _ = await self.post("op", node="1998", action="connect", target="2000", disconnect_first=True)
        self.assertEqual(status, 200)

    async def test_an_operator_may_monitor_and_send_commands(self):
        for body in ({"action": "monitor", "target": "2000"}, {"action": "local_monitor", "target": "2000"},
                     {"action": "custom", "template": TIME}):
            status, data = await self.post("op", node="1998", **body)
            self.assertEqual(status, 200, data)
        _, info = await self.call("GET", "/api/schedule", "op")
        self.assertLessEqual({"monitor", "local_monitor", "command"}, {item["id"] for item in info["actions"]})
        result = await self.engine.run_scheduled(self.job("op", "command", "1998"))
        self.assertTrue(result.startswith("ran"), result)


if __name__ == "__main__":
    unittest.main()
