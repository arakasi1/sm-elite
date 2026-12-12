"""Connection history (fork feature): one session per link, from connect to disconnect.

Off unless ``[sessions] enabled = yes``, because it stores the IP address of
every node that links in. A session is a link on a watched node, read from the
polled link list: who (node number or callsign), their description and IP,
when it connected (now minus the link's elapsed time) and disconnected (the
last poll that still listed it), the key-ups and talk time heard from it, and
its class, decided when it opens by the direction rule (``link_class``):

- Partner: the far end is a hub or repeater with an operator tag. Whoever links
  into a partner's node is classed like anywhere else.
- Club: the far end is another node this dashboard watches.
- Linked: otherwise, when a hub or repeater dialed the link out.
- Member: the far end is in an allowlist (``allowlist/<hub>``), node or callsign,
  exact match: a club hub's (one with no operator tag), or with no hubs any
  node's but a partner's.
- Visitor: everyone else.

A link between two watched nodes shows on both, so it is kept once: on the
hub end, or with no hub (or two) on the node that comes first in config order.

Sessions are written when they open and updated as they change, so a restart
finds the open ones and carries on with them instead of starting new ones.
The page and API leave the IP and ISP out for anyone below operator
(``public_view``). The ISP comes from an offline database (``isp.IspLookup``),
looked up once when a session starts.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Collection, Iterable, Iterator, Sequence
from pathlib import Path
from typing import AbstractSet, Any, Protocol, Union

from .history import KeyTracker
# The classes and their rule live in link_class; other modules import them from here too.
from .link_class import CLASSES, CLUB, LINKED, MEMBER, PARTNER, VISITOR, ClassRule, classify  # noqa: F401
from .network import is_established
from .store import SQLiteStore

log = logging.getLogger(__name__)

# Daily totals metric per class (``totals.SESSION_METRICS``), counted on the day a session connected.
CLASS_METRICS = {name: f"sessions_{name}" for name in CLASSES}
STATES = ("active", "ended")
# A link up since before a session was last seen is that session. Slack for the link timer's whole seconds.
SAME_LINK = 1.0
# A node unreadable for this long has its sessions closed at the last poll that saw them.
OFFLINE_CLOSE = 300.0
# Fields only operators and admins receive; an operator limited to some nodes, on those nodes' sessions only.
PRIVATE = ("ip", "isp")
# Whose private fields a user sees: every session's (True), none (False), or those on these nodes.
Private = Union[bool, AbstractSet[str]]
SEARCHED = ("node", "remote", "desc", "class")
MAX_ROWS = 1000

_ALLOW = re.compile(r"^/allowlist/(\d+)/([^\s:/]+)\s*:")
_ELAPSED = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2})$")


def parse_allowlist(raw: str, local: str) -> set[str]:
    """The node numbers and callsigns (upper case) in ``database show allowlist/<local>`` output."""
    found = set()
    for line in raw.replace("\r", "").split("\n"):
        line = line.strip()
        if line.lower().startswith("output:"):
            line = line.split(":", 1)[1].strip()
        match = _ALLOW.match(line)
        if match and match.group(1) == local:
            found.add(match.group(2).upper())
    return found


def _elapsed(value: Any) -> float | None:
    match = _ELAPSED.match(str(value or "").strip())
    if not match:
        return None
    hours, minutes, seconds = (int(part) for part in match.groups())
    return float(hours * 3600 + minutes * 60 + seconds)


def _clip(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _row(row: Any, now: float) -> dict[str, Any]:
    ended = row["disconnected"]
    return {
        "id": row["id"],
        "node": row["node"],
        "remote": row["remote"],
        "desc": row["desc"],
        "ip": row["ip"],
        "isp": row["isp"] or "",
        "class": row["class"],
        "direction": row["direction"],
        "connected": row["connected"],
        "disconnected": ended,
        "active": ended is None,
        "seconds": round(max(0.0, (now if ended is None else ended) - row["connected"]), 1),
        "keyups": row["keyups"],
        "talk_seconds": round(row["talk_seconds"], 1),
    }


def kept_on(node: str, remote: str, watched: Sequence[str], hubs: Collection[str]) -> bool:
    """Whether a link between ``node`` and ``remote`` is kept on ``node``: the hub end, else the first in order."""
    if remote not in watched:
        return True
    if (node in hubs) != (remote in hubs):
        return node in hubs
    return watched.index(node) < watched.index(remote)


def shows_private(private: Private, node: str) -> bool:
    """Whether a user who sees ``private`` sees the private fields of a session on ``node``."""
    return private is True or (not isinstance(private, bool) and node in private)


def public_view(item: dict[str, Any], private: Private) -> dict[str, Any]:
    """A session as sent to a user: without the private fields unless ``private`` covers its node."""
    if shows_private(private, item["node"]):
        return dict(item)
    return {key: value for key, value in item.items() if key not in PRIVATE}


class SessionStore(SQLiteStore):
    """Sessions in ``sessions.db``, kept ``keep_days`` after they end."""

    tables = ("sessions",)

    def __init__(self, path: Path, keep_days: int = 90):
        self.keep_days = keep_days
        super().__init__(path)

    def _init(self) -> None:
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY,
                node TEXT NOT NULL,
                remote TEXT NOT NULL,
                desc TEXT NOT NULL DEFAULT '',
                ip TEXT,
                class TEXT NOT NULL DEFAULT 'visitor',
                direction TEXT NOT NULL DEFAULT '',
                connected REAL NOT NULL,
                disconnected REAL,
                last_seen REAL NOT NULL,
                keyups INTEGER NOT NULL DEFAULT 0,
                talk_seconds REAL NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS sessions_link ON sessions (node, remote, connected DESC);
            CREATE INDEX IF NOT EXISTS sessions_connected ON sessions (connected DESC);
            """
        )
        # Fork feature (ISP lookup): files from before it have no ISP column.
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(sessions)")}
        if "isp" not in columns:
            self._db.execute("ALTER TABLE sessions ADD COLUMN isp TEXT NOT NULL DEFAULT ''")
        self._db.commit()

    def insert(self, node: str, remote: str, desc: str, ip: str | None, cls: str, direction: str, connected: float,
               seen: float, isp: str = "") -> int:
        """Save a new open session; its id."""
        cur = self._db.execute(
            "INSERT INTO sessions (node, remote, desc, ip, class, direction, connected, last_seen, isp)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (node, _clip(remote, 32), _clip(desc, 200), _clip(ip, 64) or None, cls, _clip(direction, 8), connected, seen,
             _clip(isp, 200)),
        )
        self._db.commit()
        return int(cur.lastrowid)

    def add_ended(self, rows: Iterable[dict[str, Any]]) -> int:
        """Save sessions that have ended (import-archive), in one go; how many.

        Each row has ``node``, ``remote``, ``desc``, ``class``, ``direction``,
        ``connected``, ``disconnected``, ``keyups`` and ``talk_seconds``; none has an IP or ISP.
        """
        cur = self._db.executemany(
            "INSERT INTO sessions (node, remote, desc, class, direction, connected, disconnected, last_seen, keyups,"
            " talk_seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(row["node"], _clip(row["remote"], 32), _clip(row["desc"], 200), row["class"], _clip(row["direction"], 8),
              row["connected"], row["disconnected"], row["disconnected"], row["keyups"], row["talk_seconds"])
             for row in rows],
        )
        self._db.commit()
        return cur.rowcount

    def open_rows(self, node: str) -> list[dict[str, Any]]:
        """The sessions on ``node`` that have not ended, as stored."""
        rows = self._db.execute("SELECT * FROM sessions WHERE node = ? AND disconnected IS NULL", (node,))
        return [dict(row) for row in rows]

    def latest(self, node: str, remote: str) -> dict[str, Any] | None:
        """The newest session between ``node`` and ``remote``, ended or not."""
        row = self._db.execute(
            "SELECT * FROM sessions WHERE node = ? AND remote = ? ORDER BY connected DESC, id DESC LIMIT 1",
            (node, remote),
        ).fetchone()
        return dict(row) if row is not None else None

    def reopen(self, session_id: int, seen: float) -> None:
        """Mark an ended session open again: its link was still up after all."""
        self._db.execute("UPDATE sessions SET disconnected = NULL, last_seen = ? WHERE id = ?", (seen, session_id))
        self._db.commit()

    def close_session(self, session_id: int, ended: float) -> None:
        """End a session at ``ended``."""
        self._db.execute(
            "UPDATE sessions SET disconnected = ?, last_seen = ? WHERE id = ?", (ended, ended, session_id)
        )
        self._db.commit()

    def seen(self, items: Iterable[tuple[int, float]]) -> None:
        """Save when each open session (id, time) was last seen up."""
        self._db.executemany("UPDATE sessions SET last_seen = ? WHERE id = ?", [(when, key) for key, when in items])
        self._db.commit()

    def add_keyup(self, session_id: int, seconds: float) -> None:
        """Count one key-up from the far end, and its talk time."""
        self._db.execute(
            "UPDATE sessions SET keyups = keyups + 1, talk_seconds = talk_seconds + ? WHERE id = ?",
            (max(0.0, seconds), session_id),
        )
        self._db.commit()

    def _where(
        self,
        since: float | None = None,
        node: str | None = None,
        cls: str | None = None,
        state: str | None = None,
        query: str = "",
        private: Private = False,
    ) -> tuple[str, list[Any]]:
        where: list[str] = []
        params: list[Any] = []
        if since is not None:
            # Every session that was up at some time since then.
            where.append("(disconnected IS NULL OR disconnected >= ?)")
            params.append(since)
        if node is not None:
            where.append("node = ?")
            params.append(node)
        if cls is not None:
            where.append("class = ?")
            params.append(cls)
        if state == "active":
            where.append("disconnected IS NULL")
        elif state == "ended":
            where.append("disconnected IS NOT NULL")
        # Searching by address or ISP would let anyone probe for one, so only those who see it may, and
        # an operator limited to some nodes only on those nodes' sessions.
        columns = SEARCHED + (PRIVATE if private is True else ())
        limited = sorted(private) if private and not isinstance(private, bool) else []
        for word in query.split()[:10]:
            pattern = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            matches = [f"{column} LIKE ? ESCAPE '\\'" for column in columns]
            params += [pattern] * len(columns)
            if limited:
                hidden = " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in PRIVATE)
                matches.append(f"(node IN ({', '.join('?' * len(limited))}) AND ({hidden}))")
                params += [*limited, *[pattern] * len(PRIVATE)]
            where.append("(" + " OR ".join(matches) + ")")
        return (f"WHERE {' AND '.join(where)}" if where else ""), params

    def find(self, limit: int = 500, now: float | None = None, **filters: Any) -> list[dict[str, Any]]:
        """Matching sessions, newest connection first. ``filters``: since, node, cls, state, query, private."""
        now = time.time() if now is None else now
        clause, params = self._where(**filters)
        rows = self._db.execute(
            f"SELECT * FROM sessions {clause} ORDER BY connected DESC, id DESC LIMIT ?",
            (*params, max(1, min(limit, MAX_ROWS))),
        )
        return [_row(row, now) for row in rows.fetchall()]

    def export(self, now: float | None = None, **filters: Any) -> Iterator[dict[str, Any]]:
        """Every matching session, newest first, for a download."""
        now = time.time() if now is None else now
        clause, params = self._where(**filters)
        for row in self._db.execute(f"SELECT * FROM sessions {clause} ORDER BY connected DESC, id DESC", params):
            yield _row(row, now)

    def count(self, **filters: Any) -> int:
        """How many sessions match; ``filters`` as for ``find``."""
        clause, params = self._where(**filters)
        return int(self._db.execute(f"SELECT COUNT(*) FROM sessions {clause}", params).fetchone()[0])

    def prune(self, now: float | None = None) -> int:
        """Remove sessions that ended more than ``keep_days`` ago; open ones stay."""
        now = time.time() if now is None else now
        cur = self._db.execute(
            "DELETE FROM sessions WHERE disconnected IS NOT NULL AND disconnected < ?", (now - self.keep_days * 86400,)
        )
        self._db.commit()
        return cur.rowcount

    def talkers(self, node: str, since: float, until: float, classes: Sequence[str], limit: int = 10) -> list[dict[str, Any]]:
        """Fork feature (stats page): who talked most on ``node`` in sessions that connected in [since, until).

        One row per far end, busiest first: its latest description and class,
        and its sessions, key-ups and talk time. Never an address.
        """
        marks = ",".join("?" for _ in classes) or "''"
        # SQLite takes the bare desc and class from the row holding MAX(connected): the latest session.
        rows = self._db.execute(
            "SELECT remote, desc, class, MAX(connected) AS latest, COUNT(*) AS sessions, SUM(keyups) AS keyups,"
            " SUM(talk_seconds) AS talk_seconds FROM sessions"
            f" WHERE node = ? AND connected >= ? AND connected < ? AND class IN ({marks})"
            " GROUP BY remote HAVING SUM(keyups) > 0 ORDER BY talk_seconds DESC, keyups DESC, remote LIMIT ?",
            (node, since, until, *classes, max(1, min(limit, 100))),
        )
        return [
            {"remote": row["remote"], "desc": row["desc"], "class": row["class"], "sessions": row["sessions"],
             "keyups": row["keyups"], "talk_seconds": round(row["talk_seconds"], 1)}
            for row in rows
        ]


class IspSource(Protocol):
    """Where ISPs come from (``isp.IspLookup``)."""

    def available(self) -> bool:
        """Whether there is a database to look in."""
        ...

    def lookup(self, ip: str | None) -> str:
        """The ISP for an address, or "" when unknown."""
        ...


class SessionTracker:
    """Turn snapshots from every watched node into sessions in ``SessionStore``.

    ``watched`` is every node in config order, ``hubs`` those with ``role =
    hub``, and ``rule`` the site's class rule (``link_class.ClassRule``: its
    partners, dialers and the allowlists' Members), shared with the engine.
    Key-ups come from a ``KeyTracker`` of its own, so they're counted whether
    or not Last heard is on. ``isp``, when given, names each new session's ISP.
    """

    def __init__(
        self, store: SessionStore, watched: Sequence[str], hubs: Sequence[str], rule: ClassRule,
        isp: IspSource | None = None,
    ):
        self.store = store
        self.isp = isp
        self.watched = list(watched)
        self.hubs = set(hubs)
        self.rule = rule
        self.keys = KeyTracker()
        # (node, remote) -> {"id", "connected", "seen"} for each open session.
        self.open: dict[tuple[str, str], dict[str, Any]] = {}
        self._loaded: set[str] = set()
        self._offline: dict[str, float] = {}

    def observe(self, snapshot: dict[str, Any], now: float) -> list[dict[str, Any]]:
        """Follow one poll; returns the sessions that just started (``node``, ``remote``, ``class``, ``connected``)."""
        node = str(snapshot.get("node"))
        finished, _changed = self.keys.observe(snapshot, now)
        for keyup in finished:
            session = self.open.get((node, keyup.source))
            if session is not None:
                self.store.add_keyup(session["id"], float(keyup.as_dict(now)["seconds"]))
        if not snapshot.get("online"):
            since = self._offline.setdefault(node, now)
            if now - since >= OFFLINE_CLOSE:
                self._close_node(node)
            return []
        self._offline.pop(node, None)
        self._load(node)
        conns = {
            str(conn.get("node")): conn
            for conn in snapshot.get("conns") or []
            # Only established links are sessions; one still connecting, or retrying a dead node, is not.
            if conn.get("node") and is_established(conn) and kept_on(node, str(conn.get("node")), self.watched, self.hubs)
        }
        for key in [key for key in self.open if key[0] == node and key[1] not in conns]:
            self._close(key)
        opened = []
        for remote, conn in conns.items():
            up_for = _elapsed(conn.get("elapsed"))
            connected = now - up_for if up_for is not None else now
            session = self.open.get((node, remote))
            adopt = True
            if session is not None:
                # The link timer only runs backwards when the link was made again; a link up since
                # after the session was last seen came back while we couldn't see it. Neither
                # depends on our clock agreeing with the node's over a long session.
                made_again = session["up_for"] is not None and up_for is not None and up_for < session["up_for"]
                if up_for is None or not (made_again or connected > session["seen"] + SAME_LINK):
                    session["seen"] = now
                    session["up_for"] = up_for if up_for is not None else session["up_for"]
                    continue
                self._close((node, remote))
                adopt = False
            started = self._start(node, remote, conn, connected, up_for, now, adopt)
            if started is not None:
                opened.append(started)
        return opened

    def _load(self, node: str) -> None:
        """Pick up the sessions left open by the last run, the first time a node answers."""
        if node in self._loaded:
            return
        self._loaded.add(node)
        for row in self.store.open_rows(node):
            self.open[(node, row["remote"])] = {"id": row["id"], "seen": row["last_seen"], "up_for": None}

    def _start(
        self, node: str, remote: str, conn: dict[str, Any], connected: float, up_for: float | None, now: float,
        adopt: bool,
    ) -> dict[str, Any] | None:
        latest = self.store.latest(node, remote) if adopt else None
        if latest is not None and connected <= latest["last_seen"] + SAME_LINK:
            # Up since before we last saw it: the session we lost sight of while the node was unreadable.
            self.store.reopen(latest["id"], now)
            self.open[(node, remote)] = {"id": latest["id"], "seen": now, "up_for": up_for}
            return None
        cls = self.rule.classify(node, remote, str(conn.get("direction") or ""))
        session_id = self.store.insert(
            node, remote, str(conn.get("desc") or ""), conn.get("ip"), cls, str(conn.get("direction") or ""), connected, now,
            self._isp(conn.get("ip")),
        )
        self.open[(node, remote)] = {"id": session_id, "seen": now, "up_for": up_for}
        return {"id": session_id, "node": node, "remote": remote, "class": cls, "connected": connected}

    def _isp(self, ip: str | None) -> str:
        if self.isp is None or not ip:
            return ""
        try:
            return self.isp.lookup(ip)
        except Exception as exc:  # noqa: BLE001 - a lookup must never cost the session
            log.warning("connection history: ISP lookup failed: %s", exc)
            return ""

    def _close(self, key: tuple[str, str]) -> None:
        session = self.open.pop(key)
        self.store.close_session(session["id"], session["seen"])

    def _close_node(self, node: str) -> None:
        for key in [key for key in self.open if key[0] == node]:
            self._close(key)

    def flush(self) -> None:
        """Save when each open session was last seen, so a restart can close the ones that dropped meanwhile."""
        self.store.seen((session["id"], session["seen"]) for session in self.open.values())

    def reload(self) -> None:
        """Forget what's open and read it again from the store (after a settings restore)."""
        self.open.clear()
        self._loaded.clear()
