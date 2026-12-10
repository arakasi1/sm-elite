"""Fork feature (site stylesheet): an optional custom.css and its self-hosted fonts."""

import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite.config import load_settings
from smelite.server import ASSETS, SECURITY_HEADERS, WEB, add_site_routes, headers, index


def _write_config(root: Path, site: str = "") -> Path:
    path = root / "smelite.ini"
    (root / "nodes.ini").write_text("[1998]\nhost = 127.0.0.1\n", encoding="utf-8")
    path.write_text(f"[server]\ndata_dir = data\n\n[site]\ntitle = Test\n{site}", encoding="utf-8")
    return path


class StylesheetSettingTests(unittest.TestCase):
    def test_default_is_custom_css_beside_the_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = load_settings(_write_config(root))
            self.assertEqual(settings.stylesheet, root.resolve() / "custom.css")

    def test_location_is_set_in_smelite_ini(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = load_settings(_write_config(root, "stylesheet = brand/site.css\n"))
            self.assertEqual(settings.stylesheet, root.resolve() / "brand" / "site.css")
            settings = load_settings(_write_config(root, "stylesheet = /srv/look/club.css\n"))
            self.assertEqual(settings.stylesheet, Path("/srv/look/club.css"))


class SiteStylesheetTests(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "smelite.ini").write_text("[server]\n", encoding="utf-8")
        self.engine = SimpleNamespace(settings=SimpleNamespace(stylesheet=self.root / "custom.css"))
        app = web.Application(middlewares=[headers])
        app["engine"] = self.engine
        app.router.add_get("/", index)
        add_site_routes(app)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.tmp.cleanup()

    async def page(self) -> str:
        response = await self.client.get("/")
        self.assertEqual(response.status, 200)
        return await response.text()

    async def test_missing_stylesheet_changes_nothing(self):
        html = await self.page()
        self.assertNotIn("site/", html)
        stock = (WEB / "index.html").read_text(encoding="utf-8")
        for name in ASSETS:
            html = re.sub(rf'"{re.escape(name)}\?v=[0-9a-f]+"', f'"{name}"', html)
        self.assertEqual(html, stock)
        self.assertEqual((await self.client.get("/site/custom.css")).status, 404)

    async def test_stylesheet_is_linked_after_the_app_css(self):
        (self.root / "custom.css").write_text(":root { --accent: #0e4b8c; }\n", encoding="utf-8")
        html = await self.page()
        link = re.search(r'<link rel="stylesheet" href="(site/custom\.css\?v=[0-9a-f]+)">', html)
        self.assertIsNotNone(link)
        self.assertGreater(link.start(), html.rindex('href="css/'))
        self.assertLess(link.start(), html.index("</head>"))
        response = await self.client.get("/" + link.group(1))
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "text/css")
        self.assertIn("--accent: #0e4b8c", await response.text())
        for key, value in SECURITY_HEADERS.items():
            self.assertEqual(response.headers.get(key), value, key)

    async def test_fonts_beside_the_stylesheet_are_served(self):
        fonts = self.root / "fonts"
        fonts.mkdir()
        (fonts / "Club-Sans.woff2").write_bytes(b"wOF2fake")
        response = await self.client.get("/site/fonts/Club-Sans.woff2")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.content_type, "font/woff2")
        self.assertEqual(await response.read(), b"wOF2fake")
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual((await self.client.get("/site/fonts/missing.woff2")).status, 404)

    async def test_only_font_files_are_served(self):
        fonts = self.root / "fonts"
        fonts.mkdir()
        (fonts / "notes.txt").write_text("secret", encoding="utf-8")
        (fonts / ".hidden.woff2").write_bytes(b"x")
        for path in ("/site/fonts/notes.txt", "/site/fonts/.hidden.woff2", "/site/fonts/..%2Fsmelite.ini",
                     "/site/fonts/%2E%2E%2Fsmelite.ini", "/site/smelite.ini", "/site/fonts/"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 404, path)


if __name__ == "__main__":
    unittest.main()
