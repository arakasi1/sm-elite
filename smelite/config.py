"""Load SM-Elite configuration.

Node stanzas accept both Allmon3 (``pass``) and supermon-ng (``passwd``).
A stanza with ``nodes=`` and no host is a menu group. ``multinodes`` lists
extra node numbers that share the stanza's AMI login. A hostless section
named after one of those numbers sets its role, label and operator.
"""

from __future__ import annotations

import configparser
import logging
import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .isp import DEFAULT_NAME as ISP_DATABASE
from .stats import STATS_MAX_GAP, STATS_MIN_GAP

log = logging.getLogger("smelite")


ROLES = ("hub", "repeater")
CONTROL_MODES = ("direct", "hub")
# Fork feature (RX level meter): the drivers whose RxAudioStats the meter reads (rxmeter.COMMANDS).
RX_METER_DRIVERS = ("usbradio", "simpleusb")


@dataclass
class NodeInfo:
    """A node's part in the network (fork feature: node roles). No role = today's behaviour."""

    label: str = ""
    role: str = ""
    operator: str = ""
    exclusive: bool = True
    control: str = "direct"
    # Fork feature (exact key-ups): repeaters' local key-ups from AMI key events; no = from polls only.
    key_events: bool = True
    # Fork feature (RX level meter): the repeater's USB driver, to read its RX level; "" = off.
    rx_meter: str = ""


@dataclass
class NodeConfig:
    node: str
    host: str
    port: int
    user: str
    password: str
    poll_interval: float = 1.0
    menu: bool = True
    system: str = "Nodes"
    voters: list[str] = field(default_factory=list)
    extras: list[str] = field(default_factory=list)
    label: str = ""
    # Fork feature (node roles): role, operator, exclusive and control; the label is ``label`` above.
    network: NodeInfo = field(default_factory=NodeInfo)
    # Roles and labels of the multinodes, from their own hostless sections.
    extra_info: dict[str, NodeInfo] = field(default_factory=dict)

    def info(self) -> NodeInfo:
        """This node's part in the network, with its label."""
        return replace(self.network, label=self.label)

    def ami(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "password": self.password,
        }


@dataclass
class GroupConfig:
    name: str
    nodes: list[str]
    system: str = "Groups"


@dataclass
class CommandTemplate:
    command: str
    label: str


@dataclass
class Settings:
    listen: list[str] = field(default_factory=lambda: ["127.0.0.1"])
    port: int = 8420
    trusted_proxies: set[str] = field(default_factory=lambda: {"127.0.0.1", "::1"})
    public: str = "read"
    data_dir: Path = Path("data")
    demo: bool = False
    config_dir: Path = Path("config")
    title: str = "SM-Elite"
    callsign: str = ""
    location: str = ""
    welcome: str = ""
    # Fork feature (site tag): shown on our own hubs and repeaters like a partner's operator tag; display only.
    site_tag: str = ""
    # Fork feature (site stylesheet): served after the app's CSS when the file exists.
    stylesheet: Path = Path("config/custom.css")
    nodes_file: Path = Path("config/nodes.ini")
    favorites_dir: Path = Path("config")
    commands_file: Path = Path("config/commands.ini")
    astdb_url: str = "https://allmondb.allstarlink.org/"
    astdb_file: Path = Path("data/astdb.txt")
    private_db: Path = Path("config/asdb.txt")
    overrides: dict[str, str] = field(default_factory=dict)
    db_refresh_minutes: int = 15
    stats_enabled: bool = True
    stats_gap: float = 2.2
    history_enabled: bool = True
    # Fork feature (daily totals): Last heard is kept 90 days, up from 30.
    history_days: int = 90
    action_days: int = 90
    kerchunk_seconds: float = 1.5
    timezone: str = ""
    # Fork feature (stats page): auto = on for sites with node roles.
    stats_page: str = "auto"
    # Fork feature (air time): how often each repeater's TX time is read from app_rpt.
    nodestat_seconds: float = 5.0
    # Fork feature (QSOs): the quiet that ends a QSO on a hub.
    qso_quiet_seconds: float = 300.0
    # Fork feature (nets): a QSO lasting this long is a net.
    net_minutes: float = 30.0
    # Fork feature (connection history): off, since it stores visitors' IP addresses.
    sessions_enabled: bool = False
    sessions_days: int = 90
    # Fork feature (ISP lookup): DB-IP's IP to ASN Lite file; sessions get an ISP only while it exists.
    isp_database: Path = Path("data") / ISP_DATABASE
    admin_enabled: bool = False
    admin_config_dir: Path = Path("/etc/asterisk")
    admin_log_file: Path = Path("/var/log/asterisk/messages.log")
    admin_helper: str = "/usr/lib/sm-elite/smelite-admin"
    sounds_dir: Path = Path("/usr/local/share/asterisk/sounds")
    voices_dir: Path = Path("/var/lib/piper-tts")
    piper: str = "/usr/bin/piper"
    sox: str = "/usr/bin/sox"
    tts_max_chars: int = 300
    system_services: list[str] = field(default_factory=lambda: ["asterisk"])
    dvswitch_file: Path = Path("config/dvswitch.ini")
    nodes: list[NodeConfig] = field(default_factory=list)
    groups: list[GroupConfig] = field(default_factory=list)
    commands: list[CommandTemplate] = field(default_factory=list)

    def node_by_id(self, node_id: str) -> NodeConfig | None:
        for node in self.nodes:
            if node.node == node_id or node_id in node.extras:
                return node
        return None

    def monitored_ids(self) -> list[str]:
        found: list[str] = []
        for node in self.nodes:
            found.append(node.node)
            found.extend(node.extras)
        return found

    def node_info(self, node_id: str) -> NodeInfo:
        """Role, label and operator of one of our nodes; empty for any other node."""
        for node in self.nodes:
            if node.node == node_id:
                return node.info()
            if node_id in node.extras:
                return node.extra_info.get(node_id, NodeInfo())
        return NodeInfo()

    def has_roles(self) -> bool:
        """True when any node has a role, which turns the fork's network features on."""
        return any(self.node_info(node).role for node in self.monitored_ids())

    def display_key(self, node: str) -> tuple:
        """Sort key for showing nodes: file order once roles are set, else node_order; other nodes after ours."""
        ids = self.monitored_ids()
        if node in ids and self.has_roles():
            return (0, ids.index(node), 0, "")
        return (1, *node_order(node))

    def display_order(self) -> list[str]:
        """Every node we watch, in the order the page shows them (see ``display_key``)."""
        return sorted(dict.fromkeys(self.monitored_ids()), key=self.display_key)


PRIVATE_NODE_LIMIT = 2000


def node_order(node: str) -> tuple[int, int, str]:
    """Public nodes first, then private ones (below 2000), each in numeric order."""
    if node.isdigit():
        number = int(node)
        return (1 if number < PRIVATE_NODE_LIMIT else 0, number, node)
    return (2, 0, node)


def _split_nodes(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


# Fork feature (node roles): role, label, operator, exclusive and control from a node's section.
def _choice(entry: configparser.SectionProxy, key: str, allowed: tuple[str, ...], default: str) -> str:
    value = entry.get(key, "").strip().lower()
    if not value:
        return default
    if value not in allowed:
        log.warning("nodes.ini [%s]: ignoring %s = %s (expected %s)", entry.name, key, value, " or ".join(allowed))
        return default
    return value


def _node_info(entry: configparser.SectionProxy) -> NodeInfo:
    exclusive = entry.get("exclusive", "").strip().lower()
    if exclusive and exclusive not in {"yes", "true", "1", "no", "false", "0"}:
        log.warning("nodes.ini [%s]: ignoring exclusive = %s (expected yes or no)", entry.name, exclusive)
    return NodeInfo(
        label=entry.get("label", "").strip(),
        role=_choice(entry, "role", ROLES, ""),
        operator=entry.get("operator", "").strip(),
        exclusive=exclusive not in {"no", "false", "0"},
        control=_choice(entry, "control", CONTROL_MODES, "direct"),
        key_events=_yes_no(entry, "key_events", True),
        rx_meter=_rx_meter(entry),
    )


# Fork feature (RX level meter): the driver named by rx_meter; "" when it is no, unset or unknown.
def _rx_meter(entry: configparser.SectionProxy) -> str:
    driver = _choice(entry, "rx_meter", (*RX_METER_DRIVERS, "no"), "no")
    return "" if driver == "no" else driver


# Fork feature (exact key-ups): a yes/no key; anything else is a warning and the default.
def _yes_no(entry: configparser.SectionProxy, key: str, default: bool) -> bool:
    value = entry.get(key, "").strip().lower()
    if value in {"yes", "true", "1"}:
        return True
    if value in {"no", "false", "0"}:
        return False
    if value:
        log.warning("nodes.ini [%s]: ignoring %s = %s (expected yes or no)", entry.name, key, value)
    return default


# Fork feature (air time, QSOs, nets): a positive number (of seconds, or ``unit``) from [history]; else a warning
# and the default.
def _seconds(history: configparser.SectionProxy | dict[str, str], key: str, default: float, unit: str = "s") -> float:
    try:
        value = float(history.get(key, default))
    except ValueError:
        value = math.nan
    if math.isfinite(value) and value > 0:
        return value
    log.warning("[history] %s %r is not usable; using %g %s", key, history.get(key), default, unit)
    return default


def _load_nodes(path: Path) -> tuple[list[NodeConfig], list[GroupConfig]]:
    if not path.is_file():
        return [], []
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read(path, encoding="utf-8")
    nodes: list[NodeConfig] = []
    groups: list[GroupConfig] = []
    # Fork feature (node roles): multinodes' own sections.
    hostless: list[configparser.SectionProxy] = []
    for section in parser.sections():
        entry = parser[section]
        host = entry.get("host", "").strip()
        listed = _split_nodes(entry.get("nodes", ""))
        if not host and listed:
            groups.append(GroupConfig(
                name=section,
                nodes=listed,
                system=entry.get("system", "Groups"),
            ))
            continue
        # Fork feature (node roles): a section with no host names a multinode.
        if not host and section.strip():
            hostless.append(entry)
            continue
        if not host or not section.strip():
            continue
        password = entry.get("pass", "") or entry.get("passwd", "")
        # Fork feature (node roles): the node's role, label and operator.
        info = _node_info(entry)
        nodes.append(NodeConfig(
            node=section.strip(),
            host=host,
            port=entry.getint("port", 5038),
            user=entry.get("user", "admin").strip() or "admin",
            password=password,
            poll_interval=entry.getfloat("pollinterval", 1.0),
            menu=entry.get("menu", "yes").strip().lower() not in {"no", "false", "0"},
            system=entry.get("system", "Nodes").strip() or "Nodes",
            voters=_split_nodes(entry.get("voters", "")),
            extras=_split_nodes(entry.get("multinodes", "")),
            label=info.label,
            network=info,
        ))
    # Fork feature (node roles): a hostless section names a multinode, which keeps its stanza's AMI login.
    for entry in hostless:
        owner = next((node for node in nodes if entry.name.strip() in node.extras), None)
        if owner is None:
            log.warning("nodes.ini [%s]: no host and not in any multinodes; ignored", entry.name)
            continue
        owner.extra_info[entry.name.strip()] = _node_info(entry)
    return nodes, groups


def _load_commands(path: Path) -> list[CommandTemplate]:
    if not path.is_file():
        return _default_commands()
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    parser.read(path, encoding="utf-8")
    commands: list[CommandTemplate] = []
    for section in parser.sections():
        if not section.lower().startswith("syscmds"):
            continue
        for command, label in parser.items(section):
            commands.append(CommandTemplate(command=command.strip(), label=label.strip() or command.strip()))
    return commands or _default_commands()


def _default_commands() -> list[CommandTemplate]:
    return [
        CommandTemplate("rpt cmd @ status 12", "Say time"),
        CommandTemplate("rpt cmd @ status 11", "Force ID"),
        CommandTemplate("rpt stats @", "Node stats"),
        CommandTemplate("rpt lstats @", "Link stats"),
        CommandTemplate("core show uptime", "Server uptime"),
    ]


def load_settings(path: Path) -> Settings:
    settings = Settings()
    if not path.is_file():
        raise FileNotFoundError(path)
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding="utf-8")
    root = path.parent
    settings.config_dir = root.resolve()

    def resolve(value: str) -> Path:
        candidate = Path(value)
        if candidate.is_absolute():
            return candidate
        return (root / candidate).resolve()

    server = parser["server"] if parser.has_section("server") else {}
    settings.listen = _split_nodes(server.get("listen", "")) or settings.listen
    settings.port = int(server.get("port", settings.port))
    if "trusted_proxies" in server:
        settings.trusted_proxies = set(_split_nodes(server["trusted_proxies"]))
    settings.public = server.get("public", settings.public).strip().lower()
    # Fork feature (public limited): a third value; anything unknown still means read.
    if settings.public not in {"read", "none", "limited"}:
        settings.public = "read"
    settings.demo = server.get("demo", "no").strip().lower() in {"yes", "true", "1"}
    settings.data_dir = resolve(server.get("data_dir", "../data"))

    site = parser["site"] if parser.has_section("site") else {}
    settings.title = site.get("title", settings.title).strip() or settings.title
    settings.callsign = site.get("callsign", "").strip()
    settings.location = site.get("location", "").strip()
    settings.welcome = site.get("welcome", "").strip()
    settings.site_tag = site.get("site_tag", "").strip()  # Fork feature (site tag)
    # Fork feature (site stylesheet).
    settings.stylesheet = resolve(site.get("stylesheet", "").strip() or "custom.css")

    nodes = parser["nodes"] if parser.has_section("nodes") else {}
    settings.nodes_file = resolve(nodes.get("file", "nodes.ini"))
    favorites = parser["favorites"] if parser.has_section("favorites") else {}
    settings.favorites_dir = resolve(favorites.get("directory", "."))
    commands = parser["commands"] if parser.has_section("commands") else {}
    settings.commands_file = resolve(commands.get("file", "commands.ini"))

    database = parser["database"] if parser.has_section("database") else {}
    settings.astdb_url = database.get("url", settings.astdb_url).strip()
    settings.astdb_file = resolve(database.get("file", "../data/astdb.txt"))
    settings.private_db = resolve(database.get("private", "asdb.txt"))
    settings.db_refresh_minutes = int(database.get("refresh_minutes", settings.db_refresh_minutes))
    if parser.has_section("node-overrides"):
        settings.overrides = {key: value.strip() for key, value in parser.items("node-overrides")}

    stats = parser["stats"] if parser.has_section("stats") else {}
    settings.stats_enabled = stats.get("enabled", "yes").strip().lower() not in {"no", "false", "0"}
    # ASL allows 30 per-node stats requests per minute per IP; never go faster.
    gap = float(stats.get("min_gap_seconds", settings.stats_gap))
    if not math.isfinite(gap):
        log.warning("[stats] min_gap_seconds %r is not finite; using the default %.1f s", stats.get("min_gap_seconds"), settings.stats_gap)
    else:
        settings.stats_gap = min(max(STATS_MIN_GAP, gap), STATS_MAX_GAP)

    history = parser["history"] if parser.has_section("history") else {}
    settings.history_enabled = history.get("enabled", "yes").strip().lower() not in {"no", "false", "0"}
    settings.history_days = max(1, int(history.get("keep_days", settings.history_days)))
    settings.action_days = max(1, int(history.get("action_days", settings.action_days)))
    # Fork feature (last heard by origin): local key-ups shorter than this are tagged as kerchunks.
    kerchunk = float(history.get("kerchunk_seconds", settings.kerchunk_seconds))
    if math.isfinite(kerchunk) and kerchunk >= 0:
        settings.kerchunk_seconds = kerchunk
    else:
        log.warning("[history] kerchunk_seconds %r is not usable; using %.1f s", history.get("kerchunk_seconds"), settings.kerchunk_seconds)
    # Fork feature (daily totals): the zone days run in; blank is the system's.
    timezone = history.get("timezone", "").strip()
    try:
        if timezone:
            ZoneInfo(timezone)
        settings.timezone = timezone
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("[history] timezone %r is not a known time zone; using the system's", timezone)
    # Fork feature (air time): seconds between NodeStat reads per repeater.
    settings.nodestat_seconds = _seconds(history, "nodestat_seconds", settings.nodestat_seconds)
    # Fork feature (QSOs): seconds of quiet on a hub that end a QSO.
    settings.qso_quiet_seconds = _seconds(history, "qso_quiet_seconds", settings.qso_quiet_seconds)
    # Fork feature (nets): minutes a QSO lasts to count as a net.
    settings.net_minutes = _seconds(history, "net_minutes", settings.net_minutes, "min")
    stats_page = history.get("stats_page", settings.stats_page).strip().lower()
    if stats_page in {"auto", "yes", "no"}:
        settings.stats_page = stats_page
    else:
        log.warning("[history] stats_page %r is not auto, yes or no; using auto", stats_page)

    sessions = parser["sessions"] if parser.has_section("sessions") else {}
    settings.sessions_enabled = sessions.get("enabled", "no").strip().lower() in {"yes", "true", "1"}
    settings.sessions_days = max(1, int(sessions.get("keep_days", settings.sessions_days)))
    isp_database = sessions.get("isp_database", "").strip()
    settings.isp_database = resolve(isp_database) if isp_database else settings.data_dir / ISP_DATABASE

    admin = parser["admin"] if parser.has_section("admin") else {}
    settings.admin_enabled = admin.get("enabled", "no").strip().lower() in {"yes", "true", "1"}
    settings.admin_config_dir = Path(admin.get("config_dir", str(settings.admin_config_dir)))
    settings.admin_log_file = Path(admin.get("log_file", str(settings.admin_log_file)))
    settings.admin_helper = admin.get("helper", settings.admin_helper).strip()

    sounds = parser["sounds"] if parser.has_section("sounds") else {}
    settings.sounds_dir = Path(sounds.get("directory", str(settings.sounds_dir)))
    settings.voices_dir = Path(sounds.get("voices", str(settings.voices_dir)))
    settings.piper = sounds.get("piper", settings.piper).strip()
    settings.sox = sounds.get("sox", settings.sox).strip()
    settings.tts_max_chars = max(20, min(int(sounds.get("max_chars", settings.tts_max_chars)), 1000))

    system = parser["system"] if parser.has_section("system") else {}
    if system.get("services"):
        names = _split_nodes(system["services"])
        settings.system_services = [name for name in names if re.fullmatch(r"[A-Za-z0-9@._:-]{1,80}", name)][:20]

    dvswitch = parser["dvswitch"] if parser.has_section("dvswitch") else {}
    settings.dvswitch_file = resolve(dvswitch.get("file", "dvswitch.ini"))

    settings.nodes, settings.groups = _load_nodes(settings.nodes_file)
    settings.commands = _load_commands(settings.commands_file)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    return settings
