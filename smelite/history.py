"""Last-heard log: who keyed up, on which node, and for how long.

app_rpt reports keying for the local receiver (RPT_RXKEYED) and for each
direct connection (SawStat PTT). A talker several hops away appears as the
direct link their audio arrived on; AMI does not identify them further.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .store import SQLiteStore

LOCAL = "local"
LOCAL_DESC = "Local radio"
MAX_TIMER = 3600
OFFLINE_GRACE = 30.0


@dataclass
class Keyup:
    node: str
    source: str
    desc: str
    started: float
    ended: float | None = None
    id: int | None = None
    seen: float = 0.0
    # Fork feature (exact key-ups): started and ended by key events (keyevents.py), so polls leave it alone.
    events: bool = False
    # Fork feature (link classes): the class of the link it came in on, when it started; "" for none.
    link_class: str = ""
    # Fork feature (linked wording): for a Linked link, the nodes behind it when it started; None for any other.
    linked: int | None = None

    def as_dict(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        end = self.ended if self.ended is not None else now
        # Fork feature (link classes, linked wording): a dict first, so the class and linked count can be added.
        row = {
            "id": self.id,
            "node": self.node,
            "source": self.source,
            "desc": self.desc,
            "kind": "local" if self.source == LOCAL else "link",
            "started": round(self.started, 1),
            "ended": None if self.ended is None else round(self.ended, 1),
            "seconds": round(max(0.0, end - self.started), 1),
            "live": self.ended is None,
        }
        if self.link_class:
            row["class"] = self.link_class
        if self.linked is not None:
            row["linked"] = self.linked
        return row


def _keyups(rows: list[Any]) -> list[dict[str, Any]]:
    """Stored rows as ``Keyup.as_dict`` rows."""
    return [
        # Fork feature (link classes, linked wording): with the class and linked count stored on the row.
        Keyup(node=row["node"], source=row["source"], desc=row["desc"], started=row["started"], ended=row["ended"],
              id=row["id"], link_class=row["class"], linked=row["linked"]).as_dict()
        for row in rows
    ]


def _timer(value: Any) -> float | None:
    if isinstance(value, (int, float)) and 0 <= value < MAX_TIMER:
        return float(value)
    return None


class KeyTracker:
    """Turn a stream of snapshots into finished key-ups."""

    def __init__(self) -> None:
        self.open: dict[tuple[str, str], Keyup] = {}
        self.offline_since: dict[str, float] = {}
        # Fork feature (exact key-ups): nodes whose local receiver the key event listener follows (keyevents.py).
        self.listened: set[str] = set()

    def live(self, node: str) -> list[Keyup]:
        return [keyup for (owner, _source), keyup in self.open.items() if owner == node]

    def observe(self, snapshot: dict[str, Any], now: float | None = None) -> tuple[list[Keyup], bool]:
        """Return key-ups that just ended, and whether the live set changed.

        A failed poll says nothing about keying, so open key-ups are left alone
        until the node has been offline for OFFLINE_GRACE seconds.
        """
        now = time.time() if now is None else now
        node = str(snapshot["node"])
        if not snapshot.get("online"):
            since = self.offline_since.setdefault(node, now)
            if now - since < OFFLINE_GRACE:
                return [], False
            return self._close_offline(node)
        self.offline_since.pop(node, None)
        conns = {str(conn.get("node")): conn for conn in snapshot.get("conns") or []}
        keyed: dict[str, tuple[str, float]] = {}
        local = self.open.get((node, LOCAL))
        # Fork feature (exact key-ups): on a listened node a poll starts no local key-up, only carries its own on.
        if snapshot.get("rx_keyed") and (node not in self.listened or (local is not None and not local.events)):
            keyed[LOCAL] = (LOCAL_DESC, now)
        for source, conn in conns.items():
            if not conn.get("ptt"):
                continue
            since = _timer(conn.get("since_key"))
            keyed[source] = (conn.get("desc") or "", now - since if since is not None else now)

        finished: list[Keyup] = []
        changed = False
        for key, keyup in list(self.open.items()):
            owner, source = key
            # Fork feature (exact key-ups): the listener ends its own key-ups.
            if owner != node or source in keyed or keyup.events:
                continue
            since = _timer((conns.get(source) or {}).get("since_unkey"))
            end = now - since if since is not None else now
            keyup.ended = max(keyup.started, keyup.seen, end)
            del self.open[key]
            changed = True
            # Fork feature (last heard by origin): short key-ups are kept; Last heard tags kerchunks.
            finished.append(keyup)
        for source, (desc, start) in keyed.items():
            if (node, source) in self.open:
                self.open[(node, source)].seen = now
                continue
            self.open[(node, source)] = Keyup(node=node, source=source, desc=desc, started=min(start, now), seen=now)
            changed = True
        return finished, changed

    def _close_offline(self, node: str) -> tuple[list[Keyup], bool]:
        """End a lost node's key-ups at the last poll that still saw them keyed."""
        finished: list[Keyup] = []
        changed = False
        for key, keyup in list(self.open.items()):
            # Fork feature (exact key-ups): a lost poll says nothing about a key-up the key event listener owns.
            if key[0] != node or keyup.events:
                continue
            keyup.ended = max(keyup.started, keyup.seen)
            del self.open[key]
            changed = True
            # Fork feature (last heard by origin): short key-ups are kept here too.
            finished.append(keyup)
        return finished, changed


class HistoryStore(SQLiteStore):
    tables = ("heard",)

    # Fork feature (daily totals): kept 90 days, up from 30.
    def __init__(self, path: Path, keep_days: int = 90):
        self.keep_days = keep_days
        super().__init__(path)

    def _init(self) -> None:
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS heard (
                id INTEGER PRIMARY KEY,
                node TEXT NOT NULL,
                source TEXT NOT NULL,
                desc TEXT NOT NULL DEFAULT '',
                started REAL NOT NULL,
                ended REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS heard_node_started ON heard (node, started DESC);
            -- Fork feature (not since joining): last_over's lookup.
            CREATE INDEX IF NOT EXISTS heard_node_source_ended ON heard (node, source, ended);
            """
        )
        # Fork feature (link classes): files from before it have no class column.
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(heard)")}
        if "class" not in columns:
            self._db.execute("ALTER TABLE heard ADD COLUMN class TEXT NOT NULL DEFAULT ''")
        # Fork feature (linked wording): nor, from before it, a linked column.
        if "linked" not in columns:
            self._db.execute("ALTER TABLE heard ADD COLUMN linked INTEGER")
        self._db.commit()

    def add(self, keyup: Keyup) -> Keyup:
        if keyup.ended is None:
            raise ValueError("only finished key-ups are stored")
        # Fork feature (link classes, linked wording): with the link's class and linked count.
        cur = self._db.execute(
            "INSERT INTO heard (node, source, desc, started, ended, class, linked) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (keyup.node, keyup.source, keyup.desc, keyup.started, keyup.ended, keyup.link_class, keyup.linked),
        )
        self._db.commit()
        keyup.id = cur.lastrowid
        return keyup

    # Fork feature (import-archive): finished key-ups from app_rpt's logs, in one go.
    def add_many(self, keyups: list[Keyup]) -> None:
        self._db.executemany(
            "INSERT INTO heard (node, source, desc, started, ended, class) VALUES (?, ?, ?, ?, ?, ?)",
            [(keyup.node, keyup.source, keyup.desc, keyup.started, keyup.ended, keyup.link_class) for keyup in keyups],
        )
        self._db.commit()

    def recent(self, nodes: list[str], limit: int = 50) -> list[dict[str, Any]]:
        if not nodes:
            return []
        marks = ",".join("?" for _ in nodes)
        rows = self._db.execute(
            f"SELECT * FROM heard WHERE node IN ({marks}) ORDER BY started DESC LIMIT ?",
            # Fork feature (last heard by origin): Engine.heard caps the limit; one transmission is several rows.
            (*nodes, max(1, limit)),
        ).fetchall()
        return _keyups(rows)

    def since(self, nodes: list[str], started: float, limit: int = 5000) -> list[dict[str, Any]]:
        """Key-ups on these nodes that started at or after ``started``, newest first."""
        if not nodes:
            return []
        marks = ",".join("?" for _ in nodes)
        rows = self._db.execute(
            f"SELECT * FROM heard WHERE node IN ({marks}) AND started >= ? ORDER BY started DESC LIMIT ?",
            (*nodes, started, limit),
        ).fetchall()
        return _keyups(rows)

    def between(self, nodes: list[str], start: float, end: float) -> list[dict[str, Any]]:
        """Every key-up on these nodes that started in [start, end), oldest first (for daily totals)."""
        if not nodes:
            return []
        marks = ",".join("?" for _ in nodes)
        rows = self._db.execute(
            f"SELECT * FROM heard WHERE node IN ({marks}) AND started >= ? AND started < ? ORDER BY started",
            (*nodes, start, end),
        ).fetchall()
        return _keyups(rows)

    # Fork feature (not since joining): read by last_over.LastOvers.
    def last_over(self, node: str, source: str) -> float | None:
        """When the last stored key-up from ``source`` heard on ``node`` ended, or None."""
        row = self._db.execute("SELECT MAX(ended) FROM heard WHERE node = ? AND source = ?", (node, source)).fetchone()
        return row[0]

    def prune(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        cur = self._db.execute("DELETE FROM heard WHERE started < ?", (now - self.keep_days * 86400,))
        self._db.commit()
        return cur.rowcount
