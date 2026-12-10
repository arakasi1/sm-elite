"""Server facts for the System page, read from /proc, /sys and a few fixed commands."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import socket
from pathlib import Path

PACKAGES = ("asl3", "asl3-asterisk", "asl3-menu", "asl3-tts", "asl3-update-nodelist")
REAL_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "vfat", "f2fs", "zfs"}
DB_LINE = re.compile(r"^/(?P<key>\S.*?)\s*:\s?(?P<value>.*)$")


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _os_name() -> str:
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"')
    return platform.system()


def _cpu_model() -> str:
    for line in _read("/proc/cpuinfo").splitlines():
        key, _, value = line.partition(":")
        if key.strip() in {"model name", "Model", "Hardware"} and value.strip():
            return value.strip()
    return platform.processor() or platform.machine()


def _memory() -> dict:
    fields = {}
    for line in _read("/proc/meminfo").splitlines():
        key, _, value = line.partition(":")
        parts = value.split()
        if parts:
            fields[key] = int(parts[0]) * 1024
    total = fields.get("MemTotal", 0)
    available = fields.get("MemAvailable", fields.get("MemFree", 0))
    swap_total = fields.get("SwapTotal", 0)
    return {
        "total": total,
        "used": max(0, total - available),
        "swap_total": swap_total,
        "swap_used": max(0, swap_total - fields.get("SwapFree", 0)),
    }


def _disks() -> list[dict]:
    seen: set[str] = set()
    disks = []
    for line in _read("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[2] not in REAL_FS or not parts[0].startswith("/dev/"):
            continue
        device, mount = parts[0], parts[1].replace("\\040", " ")
        if device in seen:
            continue
        seen.add(device)
        try:
            usage = shutil.disk_usage(mount)
        except OSError:
            continue
        disks.append({"mount": mount, "total": usage.total, "used": usage.used, "free": usage.free})
    return disks[:8]


_CPU_HWMON_NAMES = frozenset({
    "coretemp", "k10temp", "zenpower", "cpu_thermal", "soc_thermal", "cpu-thermal", "scpi_sensors",
})
# Skip these entirely: wrong sensor, and reading them can wake spindown drives.
_SKIP_HWMON_NAMES = frozenset({
    "amdgpu", "nouveau", "nvidia", "radeon", "i915",
    "drivetemp", "nvme",
})
_CPU_LABEL_HINTS = ("cpu", "core", "package", "tctl", "tdie", "soc", "pck")


def _parse_millidegree(raw: str) -> float | None:
    text = raw.strip()
    if not text.lstrip("-").isdigit():
        return None
    celsius = int(text) / 1000
    return round(celsius, 1) if celsius > 0 else None


def cpu_temp_c(
    hwmon_dir: Path | None = None,
    thermal_dir: Path | None = None,
) -> float | None:
    """CPU/SoC temperature in Celsius for the health pill and System page.

    Prefers hwmon channels that look like CPU/package sensors so a GPU or
    drive ``temp1_input`` is not mistaken for the SoC. Returns as soon as a
    preferred sensor is found. Falls back to unlabeled ``temp1_input`` on
    simple boards, then any readable thermal_zone.
    """
    hwmon = hwmon_dir or Path("/sys/class/hwmon")
    unlabeled: list[float] = []
    if hwmon.is_dir():
        for device in sorted(hwmon.glob("hwmon*")):
            name = _read(str(device / "name")).strip().lower()
            if name in _SKIP_HWMON_NAMES:
                continue
            for inp in sorted(device.glob("temp*_input")):
                value = _parse_millidegree(_read(str(inp)))
                if value is None:
                    continue
                label = _read(str(inp.with_name(inp.name.replace("_input", "_label")))).strip().lower()
                if label and any(hint in label for hint in _CPU_LABEL_HINTS):
                    return value
                if name in _CPU_HWMON_NAMES and inp.name == "temp1_input":
                    return value
                if not label and inp.name == "temp1_input":
                    unlabeled.append(value)
        if unlabeled:
            return unlabeled[0]
    thermal = thermal_dir or Path("/sys/class/thermal")
    if thermal.is_dir():
        for zone in sorted(thermal.glob("thermal_zone*")):
            value = _parse_millidegree(_read(str(zone / "temp")))
            if value is not None:
                return value
    return None


# Fork fix (machine stats in the header pill): thresholds (amber, red). Load is the 1-minute average per core.
TEMP_LIMITS_C = (65.0, 75.0)
LOAD_LIMITS_PER_CORE = (1.0, 2.0)
DISK_LIMITS_PCT = (80, 90)
_LEVELS = ("ok", "warn", "crit")


def _level(value: float, limits: tuple[float, float]) -> str:
    return _LEVELS[sum(value >= limit for limit in limits)]


def health_levels(facts: dict) -> dict:
    """``ok``/``warn``/``crit`` for each pill figure present, plus the worst as ``level``."""
    levels = {}
    if facts.get("temp_c") is not None:
        levels["temp"] = _level(facts["temp_c"], TEMP_LIMITS_C)
    if facts.get("load"):
        levels["load"] = _level(float(facts["load"][0]) / (facts.get("cores") or 1), LOAD_LIMITS_PER_CORE)
    if facts.get("disk_pct") is not None:
        levels["disk"] = _level(facts["disk_pct"], DISK_LIMITS_PCT)
    levels["level"] = max(levels.values(), key=_LEVELS.index, default="ok")
    return levels


def host_facts() -> dict:
    uptime = _read("/proc/uptime").split()
    return {
        "hostname": socket.gethostname(),
        "os": _os_name(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpu": _cpu_model(),
        "cores": os.cpu_count() or 1,
        "uptime": float(uptime[0]) if uptime else None,
        "load": [round(value, 2) for value in os.getloadavg()],
        "memory": _memory(),
        "disks": _disks(),
        "temp_c": cpu_temp_c(),
    }


async def _run(*argv: str) -> str:
    if not shutil.which(argv[0]):
        return ""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
    except (OSError, asyncio.TimeoutError):
        return ""
    return out.decode(errors="replace")


async def addresses() -> list[dict]:
    try:
        links = json.loads(await _run("ip", "-j", "-br", "addr") or "[]")
    except json.JSONDecodeError:
        return []
    found = []
    for link in links:
        if link.get("ifname") == "lo":
            continue
        addrs = [f"{a['local']}/{a['prefixlen']}" for a in link.get("addr_info", []) if not a.get("local", "").startswith("fe80:")]
        found.append({"name": link.get("ifname", ""), "state": link.get("operstate", ""), "addrs": addrs})
    return found


async def services(names: list[str]) -> list[dict]:
    if not names:
        return []
    states = (await _run("systemctl", "is-active", *names)).split()
    return [{"name": name, "state": states[i] if i < len(states) else "unknown"} for i, name in enumerate(names)]


async def packages() -> list[dict]:
    out = await _run("dpkg-query", "-W", "-f=${Package}\t${Version}\n", *PACKAGES)
    found = []
    for line in out.splitlines():
        name, _, version = line.partition("\t")
        if version.strip():
            found.append({"name": name, "version": version.strip()})
    return found


def parse_database(raw: str, limit: int = 5000) -> list[dict]:
    rows = []
    for line in raw.splitlines():
        match = DB_LINE.match(line.strip())
        if match:
            rows.append({"key": match["key"], "value": match["value"].strip()})
            if len(rows) >= limit:
                break
    return rows
