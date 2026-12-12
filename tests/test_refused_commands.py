"""A refused command says why, and Disconnect first links nothing when the disconnect-all is refused
(fork fix, arakasi1/sm-elite#54)."""

import unittest
from types import SimpleNamespace
from unittest import mock

from smelite.config import NodeConfig, Settings
from smelite.monitor import Engine
from test_advanced_drawer import CANYON, HUB, CommandCase, stock

REFUSAL = "Error: login is read-only"


class RunCommandReplyTests(unittest.IsolatedAsyncioTestCase):
    """What run_command makes of Asterisk's answer to a command."""

    async def reply(self, raw):
        settings = Settings(nodes=[NodeConfig(node="1998", host="127.0.0.1", port=5038, user="admin", password="x")])
        engine = Engine(settings, auth=None, directory=SimpleNamespace(rows={}))
        self.addAsyncCleanup(engine.close)
        engine.pool.call = mock.AsyncMock(return_value=raw)
        return await engine.run_command("rpt cmd 1998 ilink 6", "1998")

    async def test_an_error_with_only_a_message_gives_the_message(self):
        raw = "Response: Error\r\nActionID: 3\r\nMessage: Permission denied\r\n\r\n"
        self.assertEqual(await self.reply(raw), "Error: Permission denied")

    async def test_an_error_with_neither_output_nor_message_is_rejected(self):
        self.assertEqual(await self.reply("Response: Error\r\nActionID: 3\r\n\r\n"), "Error: command was rejected")

    async def test_an_empty_error_from_the_command_action_is_rejected(self):
        # Asterisk's Command action heads its output so even when the CLI command fails with none.
        raw = "Response: Error\r\nMessage: Command output follows\r\nOutput: \r\n\r\n"
        self.assertEqual(await self.reply(raw), "Error: command was rejected")

    async def test_an_error_with_output_gives_the_output(self):
        raw = "Response: Error\r\nMessage: Command output follows\r\nOutput: No such node\r\n\r\n"
        self.assertEqual(await self.reply(raw), "Error: No such node")

    async def test_a_success_drops_its_message(self):
        raw = "Response: Success\r\nMessage: Command output follows\r\nOutput: \r\n\r\n"
        self.assertEqual(await self.reply(raw), "OK")
        raw = "Response: Success\r\nMessage: Command output follows\r\nOutput: linked\r\n\r\n"
        self.assertEqual(await self.reply(raw), "linked")


class GateRefusalCase(CommandCase):
    """/api/command against an AMI login behind a gate that refuses every command, as allstar-ami-gate answers
    (arakasi1/sm-elite#75)."""

    # The gate's Message: for each refused command; it repeats it in Output: for a Command action.
    REASONS = {
        "connect": "1981 is not in connect targets",
        "monitor": "1981 is not in monitor targets",
        "disconnect": "1981 is not in disconnect targets",
        "dtmf": "dtmf is not enabled",
    }

    async def get_application(self):
        app = await super().get_application()
        # Through run_command's reading of the AMI reply, not the demo's canned answer.
        self.engine.settings.demo = False
        self.reason = ""

        async def gate(ami, send):
            return f"Response: Error\r\nActionID: 7\r\nMessage: {self.reason}\r\nOutput: {self.reason}\r\n\r\n"

        self.engine.pool.call = gate
        return app

    async def check_refusals(self, user, local):
        for action, reason in self.REASONS.items():
            with self.subTest(action):
                self.reason = reason
                body = {"digits": "*73"} if action == "dtmf" else {"target": "1981"}
                status, data = await self.post(user, node=local, action=action, **body)
                self.assertEqual(status, 200)
                self.assertEqual(data["detail"], f"Error: {reason}")
                self.assertEqual(self.entries()[-1], (user, action, local, "failed"))
                detail = self.log.recent()[0]["detail"]
                self.assertEqual(detail, f"{data['command']} · Error: {reason}")


class GateRefusalTests(GateRefusalCase):
    async def test_a_refused_advanced_command_answers_with_the_gates_reason(self):
        await self.check_refusals("ada", CANYON)


class StockGateRefusalTests(GateRefusalCase):
    """No roles: an operator's refused command answers with the reason too."""

    nodes = staticmethod(stock)

    async def test_a_refused_command_answers_with_the_gates_reason(self):
        await self.check_refusals("op", "1998")


class DisconnectFirstCase(CommandCase):
    """Disconnect first on a node with links, where Asterisk may refuse the disconnect-all."""

    refuse = True

    async def get_application(self):
        app = await super().get_application()
        recorded = self.engine.run_command

        self.answers = []

        # Outside the recorder, so self.sent still lists the refused disconnect-all.
        async def answer(text, local):
            result = await recorded(text, local)
            result = REFUSAL if self.refuse and text.endswith("ilink 6") else result
            self.answers.append(result)
            return result

        self.engine.run_command = answer
        for number in self.ours:
            self.engine.hub.snapshots[number] = {"conns": [{"node": "1995"}]}
        return app

    def details(self):
        return [row["detail"] for row in reversed(self.log.recent())]


class RefusedDisconnectFirstTests(DisconnectFirstCase):
    async def test_a_refused_disconnect_links_nothing(self):
        for action, sent, label in (("connect", "ilink 3", "connect"), ("monitor", "ilink 2", "monitor"),
                                    ("local_monitor", "ilink 8", "local monitor")):
            with self.subTest(action):
                self.sent = []
                status, data = await self.post("ada", node=HUB, action=action, target="1996", disconnect_first=True)
                self.assertEqual(status, 200)
                self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 6")])
                self.assertEqual(data["command"], f"rpt cmd {HUB} {sent} 1996")
                self.assertTrue(data["detail"].startswith(REFUSAL), data["detail"])
                self.assertIn("still up", data["detail"])
                self.assertEqual(self.entries()[-1], ("ada", label, HUB, "failed"))
                self.assertIn(REFUSAL, self.details()[-1])
        self.assertEqual([row[1] for row in self.entries()], ["connect", "monitor", "local monitor"])


class AcceptedDisconnectFirstTests(DisconnectFirstCase):
    refuse = False

    async def test_a_disconnect_that_goes_through_still_links(self):
        status, data = await self.post("ada", node=HUB, action="connect", target="1996", disconnect_first=True)
        self.assertEqual(status, 200)
        self.assertEqual(self.sent, [(HUB, f"rpt cmd {HUB} ilink 6"), (HUB, f"rpt cmd {HUB} ilink 3 1996")])
        self.assertEqual(data["detail"], self.answers[-1])
        self.assertEqual(self.entries(), [("ada", "disconnect all", HUB, "done"), ("ada", "connect", HUB, "done")])


class StockRefusedDisconnectFirstTests(DisconnectFirstCase):
    """No roles: an operator's refused Disconnect first links nothing either."""

    nodes = staticmethod(stock)

    async def test_a_refused_disconnect_links_nothing(self):
        status, data = await self.post("op", node="1998", action="connect", target="1996", disconnect_first=True)
        self.assertEqual(status, 200)
        self.assertEqual(self.sent, [("1998", "rpt cmd 1998 ilink 6")])
        self.assertIn(REFUSAL, data["detail"])
        self.assertEqual(self.entries(), [("op", "connect", "1998", "failed")])


if __name__ == "__main__":
    unittest.main()
