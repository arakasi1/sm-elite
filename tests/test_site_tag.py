"""The site tag (fork feature, arakasi1/sm-elite#78), through the HTTP app.

``[site] site_tag`` tags the site's own hubs and repeaters the way a partner's
``operator`` tag marks theirs. It's display only: no class, partner rule or
permission changes. What someone who isn't logged in gets under
``public = limited`` is in test_public_limited.py.
"""

import tempfile
import unittest
from pathlib import Path

from smelite.config import load_settings
import test_link_classes as link_classes
from test_link_classes import HUB, HUB_CLASSES, HUB_LINKS, HUB_DEMO, ClassApp, snap

TAG = "HDC"  # a made-up site tag
OURS = ("1993", "1994", "1995", "1990", "1991", "1992")  # the hub demo's own hubs and repeaters
PARTNERS = ("1996", "1997")  # the partner's repeater and hub, tagged VRA


def tagged(settings, tag=TAG):
    settings.site_tag = tag
    return settings


class SiteTagSettingTests(unittest.TestCase):
    def load(self, site):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "smelite.ini"
            path.write_text(f"[site]\n{site}", encoding="utf-8")
            return load_settings(path).site_tag

    def test_read_from_the_site_section_and_off_when_unset(self):
        self.assertEqual(self.load("site_tag =  HDC \n"), "HDC")
        self.assertEqual(self.load("title = Demo\n"), "")


class SiteTagTests(ClassApp):
    """The hub demo's nodes with a site tag: our hubs and repeaters carry it, the partner's hub keeps its own."""

    def settings(self):
        return tagged(load_settings(HUB_DEMO))

    async def test_our_hubs_and_repeaters_carry_the_tag_and_the_partners_keep_their_operator_tag(self):
        nodes = (await self.get("/api/bootstrap"))["nodes"]
        self.assertEqual({node["id"]: node.get("site_tag") for node in nodes},
                         {**dict.fromkeys(OURS, TAG), **dict.fromkeys(PARTNERS)})
        # Display only: the tag never becomes an operator tag, which is what makes a partner.
        self.assertEqual({node["id"]: node["operator"] for node in nodes},
                         {**dict.fromkeys(OURS, ""), **dict.fromkeys(PARTNERS, "VRA")})

    async def test_classes_are_unchanged_so_our_nodes_stay_club(self):
        await self.engine.refresh_members()
        await self.poll(snap(HUB, *HUB_LINKS))
        data = await self.socket_snapshot(HUB)
        self.assertEqual({row["node"]: row["class"] for row in data["conns"]}, HUB_CLASSES)

    async def test_every_login_role_gets_the_same_tags(self):
        for role in ("viewer", "operator", "admin"):
            nodes = (await self.get("/api/bootstrap", token=self.log_in(role)))["nodes"]
            self.assertEqual({node.get("site_tag") for node in nodes}, {TAG, None}, role)


class UntaggedTests(ClassApp):
    """Without the setting, the startup data has no site tag anywhere."""

    SESSIONS = False

    def settings(self):
        return tagged(load_settings(HUB_DEMO), "")

    async def test_no_site_tag_without_the_setting(self):
        nodes = (await self.get("/api/bootstrap"))["nodes"]
        self.assertEqual([node["id"] for node in nodes if "site_tag" in node], [])


class NoRolesSiteTagTests(ClassApp):
    """A site with no role keys and a site tag: no node has a role, so nothing is tagged and the page is unchanged."""

    SESSIONS = False

    def settings(self):
        return tagged(link_classes.NoRolesTests.settings(self))

    async def test_no_node_is_tagged(self):
        startup = await self.get("/api/bootstrap")
        self.assertFalse(startup["network"])
        self.assertEqual([set(node) & {"site_tag"} for node in startup["nodes"]], [set(), set()])


if __name__ == "__main__":
    unittest.main()
