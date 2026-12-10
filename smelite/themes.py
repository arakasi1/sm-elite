"""Site-wide default theme. The colors themselves live in web/js/theme.js."""

from __future__ import annotations

import re
from typing import Any

# Fork feature (light theme): "daylight" is the fork's light theme; the rest are upstream's, unchanged.
BUILT_IN = ("dark", "light", "blue", "green", "seafoam", "neon-purple", "daylight")
COLOR_KEYS = (
    "bg", "bg-raise", "line", "text", "muted", "accent", "accent-ink",
    "local", "network", "telemetry", "playback", "idle", "linked", "keyed", "danger", "heat",
)
# Fills keys that older custom themes omit after a new status color is added.
DEFAULT_COLORS = {
    "local": "#e39b2b",
    "network": "#3db7e8",
    "telemetry": "#b79af0",
    "playback": "#ef7aa8",
    "linked": "#3dbe86",
    "keyed": "#e39b2b",
    "heat": "#c4473a",
    "idle": "#6d8294",
    "danger": "#e15d5d",
}
HEX = re.compile(r"#[0-9a-fA-F]{6}")
# Fork feature (theme fonts): a custom theme may name a font family, which goes
# into a CSS font-family list, so only plain family names are allowed.
# web/js/theme.js has the same pattern as THEME_FONT.
FONT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,59}")


def clean(value: Any) -> dict | None:
    """A built-in theme as {"id"}, a custom one as {"id": "custom", "label", "colors"}, or None for the stock look."""
    if value in (None, "", {}):
        return None
    if not isinstance(value, dict):
        raise ValueError("pick a theme")
    theme_id = str(value.get("id") or "")
    if theme_id in BUILT_IN:
        return {"id": theme_id}
    if theme_id != "custom":
        raise ValueError("unknown theme")
    colors = value.get("colors")
    if not isinstance(colors, dict):
        raise ValueError("a custom theme needs every color as #rrggbb")
    cleaned: dict[str, str] = {}
    for key in COLOR_KEYS:
        raw = str(colors.get(key) or "")
        if not HEX.fullmatch(raw):
            raw = DEFAULT_COLORS.get(key, "")
        if not HEX.fullmatch(raw):
            raise ValueError("a custom theme needs every color as #rrggbb")
        cleaned[key] = raw.lower()
    label = " ".join(str(value.get("label") or "").split())[:40] or "Custom"
    # Fork feature (theme fonts): a custom theme may carry a font family.
    theme = {"id": "custom", "label": label, "colors": cleaned}
    font = clean_font(value.get("font"))
    if font:
        theme["font"] = font
    return theme


def clean_font(value: Any) -> str:
    """A custom theme's font family name with spaces tidied, or "" for none."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("a theme font is a family name")
    name = " ".join(value.split())
    if name and not FONT.fullmatch(name):
        raise ValueError("a theme font is a family name of letters, digits, spaces and hyphens")
    return name


def label(theme: dict | None) -> str:
    if theme is None:
        return "stock dark"
    return theme.get("label") or theme["id"]
