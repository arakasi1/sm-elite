"""Fork feature (repeater health, arakasi1/sm-elite#49): a health dot from each repeater's own machine stats.

A node running the node status updater (supermon-ng's, or allstar-ami-gate's
node stats) publishes ``cpu_temp``, ``cpu_load``, ``cpu_up``, ``DISK`` and
``cpu_cores`` as app_rpt variables. ``summary`` reads them into the header
pill's figures and levels (``sysinfo.health_levels``), so a repeater's dot
turns amber and red at the same limits as the pill.

The variables themselves never leave the server (#57). Only the summary goes
out, as the socket's ``repeater_health`` message, and only to pages that may see
the hub's own figures (``limited_view.may_see_host``).
"""

from __future__ import annotations

import math
import re

from .sysinfo import health_levels

_TEMP = re.compile(r"(-?\d+(?:\.\d+)?)\s*°?\s*([CF])?\b", re.IGNORECASE)
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_DISK_PCT = re.compile(r"(?<!\d)(\d{1,3})\s*%")
_CORES = re.compile(r"[0-9]{1,4}")
_UP = re.compile(r"^up\s+", re.IGNORECASE)
# Uptime is shown as published, so a node can't fill the page with it.
UPTIME_CHARS = 60
MAX_CORES = 1024


# A real figure is short. Longer counts as unreadable, which also keeps _TEMP's
# backtracking on a long run of digits from stalling the poll.
FIGURE_CHARS = 256


def _celsius(text: str) -> float | None:
    if len(text) > FIGURE_CHARS:
        return None
    match = _TEMP.search(text)
    if not match:
        return None
    reading = float(match.group(1))
    if not math.isfinite(reading):
        return None
    if (match.group(2) or "C").upper() == "F":
        reading = (reading - 32) * 5 / 9
    return round(reading, 1)


def _cores(text: str) -> int:
    """The node's CPU cores; a node that doesn't say counts as one."""
    return int(text) if _CORES.fullmatch(text) and 0 < int(text) <= MAX_CORES else 1


def summary(variables: dict[str, str]) -> dict | None:
    """The dot's figures and levels from a node's variables, or None without a temperature, load or disk figure.

    Unreadable figures count as missing. The levels are the header pill's
    (``sysinfo.health_levels``): temperature in °C, load per core, disk percent.
    """
    facts: dict = {}
    temp_c = _celsius(variables.get("cpu_temp") or "")
    if temp_c is not None:
        facts["temp_c"] = temp_c
    # Non-finite numbers would go out as Infinity, which isn't JSON.
    load = [float(value) for value in _NUMBER.findall(variables.get("cpu_load") or "")[:3]]
    load = load if all(math.isfinite(value) for value in load) else []
    if load:
        facts["load"] = load
        facts["cores"] = _cores((variables.get("cpu_cores") or "").strip())
    disk = _DISK_PCT.search(variables.get("DISK") or "")
    if disk and int(disk.group(1)) <= 100:
        facts["disk_pct"] = int(disk.group(1))
    # The bundled updater quotes its values (cpu_up="Up 2 days").
    uptime = _UP.sub("", (variables.get("cpu_up") or "").strip().strip('"').strip())[:UPTIME_CHARS]
    if uptime:
        facts["uptime"] = uptime
    # Uptime alone has no limits to colour a dot by.
    if not facts.keys() & {"temp_c", "load", "disk_pct"}:
        return None
    facts["levels"] = health_levels(facts)
    return facts
