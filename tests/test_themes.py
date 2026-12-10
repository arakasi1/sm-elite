import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from smelite import themes
from smelite.auth import AuthStore
from smelite.server import site_disconnect_first_set, site_theme_set

THEME_JS = Path(__file__).resolve().parent.parent / "web" / "js" / "theme.js"
COLORS = {key: "#123abc" for key in themes.COLOR_KEYS}


class CleanTests(unittest.TestCase):
    def test_built_in_and_custom_themes(self):
        self.assertIsNone(themes.clean(None))
        self.assertEqual(themes.clean({"id": "seafoam", "colors": {"bg": "x"}}), {"id": "seafoam"})
        custom = themes.clean({"id": "custom", "label": "  Club   colors ", "colors": {**COLORS, "bg": "#ABCDEF", "extra": "#000000"}})
        self.assertEqual(custom["label"], "Club colors")
        self.assertEqual(custom["colors"]["bg"], "#abcdef")
        self.assertNotIn("extra", custom["colors"])

    def test_bad_themes_are_refused(self):
        for bad in ("dark", {"id": "rainbow"}, {"id": "custom", "colors": {**COLORS, "text": "red"}},
                    {"id": "custom", "colors": {**COLORS, "bg": "#fff;}body{"}}):
            with self.assertRaises(ValueError, msg=bad):
                themes.clean(bad)

    def test_missing_status_colors_use_defaults(self):
        colors = {key: value for key, value in COLORS.items() if key != "keyed"}
        cleaned = themes.clean({"id": "custom", "label": "Club", "colors": colors})
        self.assertEqual(cleaned["colors"]["keyed"], themes.DEFAULT_COLORS["keyed"])
        self.assertEqual(cleaned["colors"]["bg"], COLORS["bg"])

    def test_custom_theme_carries_a_font(self):
        cleaned = themes.clean({"id": "custom", "label": "Club", "colors": COLORS, "font": "  Open   Sans "})
        self.assertEqual(cleaned["font"], "Open Sans")
        self.assertNotIn("font", themes.clean({"id": "custom", "label": "Club", "colors": COLORS, "font": " "}))
        self.assertNotIn("font", themes.clean({"id": "custom", "label": "Club", "colors": COLORS}))
        self.assertEqual(themes.clean({"id": "light", "font": "Open Sans"}), {"id": "light"})

    def test_bad_fonts_are_refused(self):
        # The name lands in a CSS font-family list, so anything but a plain family name is refused.
        for bad in ('Open Sans"; } body { x', "url(https://fonts.example/x)", "Sans;", "A" * 61, ["Open Sans"]):
            with self.assertRaises(ValueError, msg=bad):
                themes.clean({"id": "custom", "label": "Club", "colors": COLORS, "font": bad})

    def test_matches_the_browser_side(self):
        source = THEME_JS.read_text(encoding="utf-8")
        built_in = re.findall(r'^\s+id: "([a-z-]+)", label:', source, re.M)
        self.assertEqual(tuple(built_in), themes.BUILT_IN)
        keys = re.findall(r'\{ key: "([a-z-]+)", label:', source)
        self.assertEqual(sorted(keys), sorted(themes.COLOR_KEYS))
        font = re.search(r"^const THEME_FONT = /\^(.+)\$/;$", source, re.M)
        self.assertEqual(font.group(1), themes.FONT.pattern)


def _built_in_colors(theme_id: str) -> dict[str, str]:
    source = THEME_JS.read_text(encoding="utf-8")
    block = re.search(rf'id: "{theme_id}", label: "[^"]+",\s*colors: \{{(.*?)\}},', source, re.S).group(1)
    return {key.strip('"'): value for key, value in re.findall(r'("[a-z-]+"|[a-z]+): "(#[0-9a-f]{6})"', block)}


def _luminance(color: str) -> float:
    channels = []
    for at in (1, 3, 5):
        value = int(color[at:at + 2], 16) / 255
        channels.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast(a: str, b: str) -> float:
    light, dark = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def _tint(color: str, percent: int, base: str) -> str:
    """CSS color-mix(in srgb, color percent%, base)."""
    mixed = [
        round(int(color[at:at + 2], 16) * percent / 100 + int(base[at:at + 2], 16) * (100 - percent) / 100)
        for at in (1, 3, 5)
    ]
    return "#" + "".join(f"{value:02x}" for value in mixed)


class DaylightThemeTests(unittest.TestCase):
    """Fork feature (light theme): the built-in Daylight theme meets WCAG AA where app.css uses its colors."""

    def setUp(self):
        self.colors = _built_in_colors("daylight")

    def test_has_every_color(self):
        self.assertEqual(sorted(self.colors), sorted(themes.COLOR_KEYS))

    def test_text_meets_aa(self):
        c = self.colors
        pairs = [
            ("text", c["text"], c["bg"]), ("text on panels", c["text"], c["bg-raise"]),
            ("secondary text", c["muted"], c["bg-raise"]), ("secondary text on page", c["muted"], c["bg"]),
            ("button text", c["accent-ink"], c["accent"]), ("links", c["accent"], c["bg-raise"]),
        ]
        # Status colors are text on panels, and on their own tint in the transmit banner and keyed rows.
        for key in ("local", "network", "telemetry", "playback", "linked", "keyed", "danger", "heat"):
            pairs.append((key, c[key], c["bg-raise"]))
        for key in ("local", "network", "telemetry", "playback"):
            pairs.append((f"{key} banner", c[key], _tint(c[key], 22, c["bg"])))
        pairs.append(("keyed row", c["keyed"], _tint(c["keyed"], 24, c["bg-raise"])))
        for name, fore, back in pairs:
            self.assertGreaterEqual(_contrast(fore, back), 4.5, name)
        self.assertGreaterEqual(_contrast(c["idle"], c["bg-raise"]), 3, "idle lamp")

    def test_one_accent_means_on_the_air(self):
        c = self.colors
        self.assertEqual(c["local"], c["network"])
        self.assertEqual(c["keyed"], c["local"])
        self.assertNotEqual(c["accent"], c["local"])


@web.middleware
async def token_user(request, handler):
    token = request.headers.get("X-Token")
    request["token"] = token
    request["user"] = request.app["engine"].auth.user_for_token(token) if token else None
    try:
        return await handler(request)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)


class SiteThemeTests(AioHTTPTestCase):
    async def get_application(self):
        self.tmp = tempfile.TemporaryDirectory()
        auth = AuthStore(Path(self.tmp.name) / "smelite.db")
        auth.create_user("ada", "long-password", "admin")
        auth.create_user("op", "long-password", "operator")
        self.recorded = []
        self.engine = SimpleNamespace(
            auth=auth,
            record=lambda user, action, **fields: self.recorded.append((user, action, fields.get("detail"))),
        )
        self.ada = auth.create_session(auth.get_user("ada"))
        self.op = auth.create_session(auth.get_user("op"))
        app = web.Application(middlewares=[token_user])
        app["engine"] = self.engine
        app.router.add_post("/api/site/theme", site_theme_set)
        app.router.add_post("/api/site/disconnect-first", site_disconnect_first_set)
        return app

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.engine.auth.close()
        self.tmp.cleanup()

    async def post(self, token, theme):
        return await self.client.post("/api/site/theme", headers={"X-Token": token}, json={"theme": theme})

    async def test_only_admins_set_it(self):
        self.assertEqual((await self.post(self.op, {"id": "light"})).status, 401)
        self.assertIsNone(self.engine.auth.get_setting("theme"))

    async def test_set_custom_then_clear(self):
        response = await self.post(self.ada, {"id": "custom", "label": "Club", "colors": COLORS})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["site_theme"]["label"], "Club")
        self.assertIn('"Club"', self.engine.auth.get_setting("theme"))
        self.assertEqual((await self.post(self.ada, {"id": "rainbow"})).status, 400)
        self.assertEqual((await self.post(self.ada, None)).status, 200)
        self.assertIsNone(self.engine.auth.get_setting("theme"))
        self.assertEqual([entry[2] for entry in self.recorded], ["Club", "stock dark"])

    async def test_site_theme_keeps_its_font(self):
        response = await self.post(self.ada, {"id": "custom", "label": "Club", "colors": COLORS, "font": "Open Sans"})
        self.assertEqual((await response.json())["site_theme"]["font"], "Open Sans")
        self.assertIn('"font": "Open Sans"', self.engine.auth.get_setting("theme"))
        bad = await self.post(self.ada, {"id": "custom", "label": "Club", "colors": COLORS, "font": "x;}"})
        self.assertEqual(bad.status, 400)
        self.assertIn('"Open Sans"', self.engine.auth.get_setting("theme"))

    async def test_disconnect_first_default(self):
        denied = await self.client.post(
            "/api/site/disconnect-first", headers={"X-Token": self.op}, json={"enabled": True}
        )
        self.assertEqual(denied.status, 401)
        on = await self.client.post(
            "/api/site/disconnect-first", headers={"X-Token": self.ada}, json={"enabled": True}
        )
        self.assertEqual(on.status, 200)
        self.assertTrue((await on.json())["disconnect_first_default"])
        self.assertEqual(self.engine.auth.get_setting("disconnect_first"), "yes")
        off = await self.client.post(
            "/api/site/disconnect-first", headers={"X-Token": self.ada}, json={"enabled": False}
        )
        self.assertEqual(off.status, 200)
        self.assertFalse((await off.json())["disconnect_first_default"])
        self.assertEqual(self.engine.auth.get_setting("disconnect_first"), "no")
        self.assertEqual([entry[2] for entry in self.recorded if entry[1] == "set disconnect first default"], ["on", "off"])


if __name__ == "__main__":
    unittest.main()
