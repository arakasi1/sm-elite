"""Action log: who changed what on the node, and when.

Every control action, admin change, and login is one row, with its result:
done, refused (the dashboard said no), or failed (it tried and the node or
server did not do it). Only admins can read it. Passwords and file contents
are never stored.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .store import SQLiteStore

MAX_FIELD = 200
# Fork feature (action log): each entry's result, and the filters, search and export below.
DONE = "done"
REFUSED = "refused"
FAILED = "failed"
RESULTS = (DONE, REFUSED, FAILED)
# The detail of a failed login whose typed name matches no account; such names stay out of the user choices.
UNKNOWN_USERNAME = "unknown username"
SEARCHED = ("user", "peer", "action", "node", "target", "detail", "result")


def _clip(value: Any, limit: int = MAX_FIELD) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _where(
    *,
    since: float | None = None,
    user: str | None = None,
    action: str | None = None,
    node: str | None = None,
    result: str | None = None,
    query: str = "",
) -> tuple[list[str], list[Any]]:
    """SQL conditions for the filters; each word of ``query`` must appear in some column."""
    where: list[str] = []
    params: list[Any] = []
    if since is not None:
        where.append("at >= ?")
        params.append(since)
    for column, value in (("user", user), ("action", action), ("node", node), ("result", result)):
        if value is not None:
            where.append(f"{column} = ?")
            params.append(value)
    for word in query.split()[:10]:
        pattern = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(" + " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in SEARCHED) + ")")
        params += [pattern] * len(SEARCHED)
    return where, params


def _clause(where: list[str]) -> str:
    return f"WHERE {' AND '.join(where)}" if where else ""


def _entry(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "at": row["at"],
        "user": row["user"],
        "peer": row["peer"],
        "action": row["action"],
        "node": row["node"],
        "target": row["target"],
        "detail": row["detail"],
        "result": row["result"],
    }


class ActionLog(SQLiteStore):
    tables = ("actions",)

    def __init__(self, path: Path, keep_days: int = 90):
        self.keep_days = keep_days
        self._pruned_at = 0.0
        super().__init__(path)

    def _init(self) -> None:
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS actions (
                id INTEGER PRIMARY KEY,
                at REAL NOT NULL,
                user TEXT NOT NULL,
                peer TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                node TEXT NOT NULL DEFAULT '',
                target TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                result TEXT NOT NULL DEFAULT 'done'
            );
            CREATE INDEX IF NOT EXISTS actions_at ON actions (at DESC);
            """
        )
        # Fork feature (action log): files from before results gain the column.
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(actions)")}
        if "result" not in columns:
            self._db.execute("ALTER TABLE actions ADD COLUMN result TEXT NOT NULL DEFAULT 'done'")
            # Files from before results logged a wrong password as its own action.
            self._db.execute("UPDATE actions SET result = ? WHERE action = 'login failed'", (FAILED,))
        self._db.commit()

    def add(
        self,
        user: str,
        action: str,
        *,
        node: str = "",
        target: str = "",
        detail: str = "",
        peer: str = "",
        result: str = DONE,
        now: float | None = None,
    ) -> None:
        now = time.time() if now is None else now
        # Fork feature (action log): an unknown result is a bug in the caller; never let it pass as done.
        result = result if result in RESULTS else FAILED
        self._db.execute(
            "INSERT INTO actions (at, user, peer, action, node, target, detail, result) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (now, _clip(user, 64), _clip(peer, 64), _clip(action, 64), _clip(node, 32), _clip(target, 64), _clip(detail),
             result),
        )
        self._db.commit()
        self.prune(now)

    def recent(
        self,
        limit: int = 200,
        before: float | None = None,
        before_id: int | None = None,
        **filters: Any,
    ) -> list[dict[str, Any]]:
        """Newest first. Page with the last row's exact ``at`` and ``id``, so equal times are neither repeated nor skipped.

        Fork feature (action log): ``filters`` are those of ``_where``: since, user, action, node, result, query.
        """
        limit = max(1, min(limit, 1000))
        where, params = _where(**filters)
        if before is not None and before_id is None:
            where.append("at < ?")
            params.append(before)
        elif before is not None:
            where.append("(at < ? OR (at = ? AND id < ?))")
            params += [before, before, before_id]
        rows = self._db.execute(
            f"SELECT * FROM actions {_clause(where)} ORDER BY at DESC, id DESC LIMIT ?", (*params, limit),
        )
        return [_entry(row) for row in rows.fetchall()]

    def export(self, **filters: Any) -> Iterator[dict[str, Any]]:
        """Every matching entry, newest first, for a download."""
        where, params = _where(**filters)
        for row in self._db.execute(f"SELECT * FROM actions {_clause(where)} ORDER BY at DESC, id DESC", params):
            yield _entry(row)

    def choices(self, since: float | None = None) -> dict[str, list[str]]:
        """The users, actions and nodes seen since ``since``, for the page's filter lists."""
        where, params = _where(since=since)
        found = {}
        for key, column in (("users", "user"), ("actions", "action"), ("nodes", "node")):
            extra = [f"{column} != ''"]
            if column == "user":
                # A name typed at a failed login that matches no account may be a password, so it is not offered.
                extra.append(f"NOT (action = 'login failed' AND detail = '{UNKNOWN_USERNAME}')")
            clause = _clause([*where, *extra])
            rows = self._db.execute(f"SELECT DISTINCT {column} FROM actions {clause} ORDER BY {column}", params)
            found[key] = [row[0] for row in rows]
        return found

    def prune(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        if now - self._pruned_at < 3600:
            return 0
        self._pruned_at = now
        cur = self._db.execute("DELETE FROM actions WHERE at < ?", (now - self.keep_days * 86400,))
        self._db.commit()
        return cur.rowcount
