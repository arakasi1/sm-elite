"""Command templates (general fix): only operator accounts and admins get commands.ini's raw templates."""

import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.auth import AuthStore, User
from smelite.config import CommandTemplate, Settings
from smelite.monitor import Engine
from smelite.server import bootstrap, commands_list

CONFIGURED = [{"label": "Status", "command": "rpt status %node%"}]


class CommandsAccessTests(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        data = Path(self.tmp.name)
        self.auth = AuthStore(data / "smelite.db")
        settings = Settings(
            public="read", data_dir=data, favorites_dir=data, nodes=[],
            commands=[CommandTemplate(command=item["command"], label=item["label"]) for item in CONFIGURED],
        )
        engine = Engine(settings, auth=self.auth, directory=None)

        @web.middleware
        async def role_user(request, handler):
            role = request.headers.get("X-Role")
            request["user"] = User(name="someone", role=role, nodes=None) if role else None
            return await handler(request)

        app = web.Application(middlewares=[role_user])
        app["engine"] = engine
        app.router.add_get("/api/bootstrap", bootstrap)
        app.router.add_get("/api/commands", commands_list)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.auth.close()
        self.tmp.cleanup()

    async def ask(self, path, role=None):
        response = await self.client.get(path, headers={"X-Role": role} if role else {})
        return response.status, await response.json()

    async def test_not_logged_in_and_viewer_get_no_templates(self):
        for role in (None, "viewer"):
            status, _ = await self.ask("/api/commands", role)
            self.assertEqual(status, 401, role)
            status, body = await self.ask("/api/bootstrap", role)
            self.assertEqual((status, body["commands"]), (200, []), role)

    async def test_operator_and_admin_still_get_the_configured_commands(self):
        for role in ("operator", "admin"):
            status, body = await self.ask("/api/commands", role)
            self.assertEqual((status, body["commands"]), (200, CONFIGURED), role)
            status, body = await self.ask("/api/bootstrap", role)
            self.assertEqual((status, body["commands"]), (200, CONFIGURED), role)


if __name__ == "__main__":
    unittest.main()
