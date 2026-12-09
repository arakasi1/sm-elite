"""AllStar node directory.

The public file is ``node|call|description|location``. A private overlay
uses the same columns and wins on duplicate node numbers, which is how
AllScan's asdb.txt replaces directory text for private nodes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from pathlib import Path

import aiohttp

log = logging.getLogger("smelite")

# Public AllStar feeds use numeric node ids; HTML nav lines like
# ``Home | Status | Help | Contact`` must not replace a good cache.
_NODE_ID = re.compile(r"^[0-9]{1,8}$")


def parse_directory(text: str) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        parts = line.split("|")
        if len(parts) < 4:
            continue
        node = parts[0].strip()
        if not _NODE_ID.fullmatch(node):
            continue
        found[node] = {
            "call": parts[1].strip(),
            "desc": parts[2].strip(),
            "location": parts[3].strip(),
        }
    return found


def search_directory(
    rows: dict[str, dict[str, str]],
    query: str,
    limit: int = 25,
) -> tuple[list[dict[str, str]], int]:
    """Match every word of the query against node, call, description, and location.

    Ranked: exact node, exact callsign, node or callsign prefix, then the rest
    by node number. Returns the page of matches and the total match count.
    """
    words = query.lower().split()
    if not words:
        return [], 0
    ranked: list[tuple[int, int, str]] = []
    for node, row in rows.items():
        call = row.get("call", "").lower()
        text = " ".join((node, call, row.get("desc", ""), row.get("location", ""))).lower()
        if not all(word in text for word in words):
            continue
        first = words[0]
        if node == first:
            rank = 0
        elif call == first:
            rank = 1
        elif node.startswith(first) or call.startswith(first):
            rank = 2
        else:
            rank = 3
        ranked.append((rank, int(node) if node.isdigit() else 10**9, node))
    ranked.sort()
    page = [{"node": node, **rows[node]} for _rank, _num, node in ranked[: max(1, limit)]]
    return page, len(ranked)


class NodeDirectory:
    def __init__(self, public_file: Path, private_file: Path, url: str, refresh_minutes: int):
        self.public_file = public_file
        self.private_file = private_file
        self.url = url
        self.refresh_seconds = max(60, refresh_minutes * 60)
        self.public_rows: dict[str, dict[str, str]] = {}
        self.rows: dict[str, dict[str, str]] = {}
        self.loaded_at = 0.0

    def _merge(self, public: dict[str, dict[str, str]], private: dict[str, dict[str, str]]) -> None:
        self.public_rows = dict(public)
        rows = dict(public)
        rows.update(private)
        self.rows = rows

    def _read_file(self, path: Path) -> dict[str, dict[str, str]]:
        if not path.is_file():
            return {}
        return parse_directory(path.read_text(encoding="utf-8", errors="replace"))

    def load_files(self) -> None:
        self._merge(self._read_file(self.public_file), self._read_file(self.private_file))
        self.loaded_at = time.time()

    def _reload_after_failure(self) -> None:
        """Advance ``loaded_at`` without dropping the last good public snapshot.

        Rebuild from the stored public snapshot plus the current private file so
        removed private overrides disappear. Always bump ``loaded_at`` even when
        a local read fails, so the loop backs off for a full refresh interval.
        """
        public = dict(self.public_rows)
        try:
            if self.public_file.is_file():
                loaded = self._read_file(self.public_file)
                if loaded:
                    public = loaded
        except OSError as exc:
            log.warning("node directory public reload failed: %s; keeping memory snapshot", exc)
        try:
            private = self._read_file(self.private_file)
            self._merge(public, private)
        except OSError as exc:
            log.warning("node directory private reload failed: %s; keeping memory snapshot", exc)
        self.loaded_at = time.time()

    def needs_refresh(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return (now - self.loaded_at) >= self.refresh_seconds

    async def refresh(self, session) -> None:
        """Download the public directory, then re-read the private overlay.

        Network and write failures still advance ``loaded_at`` so the directory
        loop waits the normal refresh interval instead of retrying every 30
        seconds, without wiping the last good public rows when the file is gone.
        """
        if not self.url:
            self.load_files()
            return
        try:
            async with session.get(self.url, timeout=30) as response:
                if response.status != 200:
                    self._reload_after_failure()
                    return
                text = await response.text(errors="replace")
            if not parse_directory(text):
                # An empty body or an HTML error page; keep the copy we have.
                log.warning("node directory download had no entries; keeping %s", self.public_file)
                self._reload_after_failure()
                return
            self.public_file.parent.mkdir(parents=True, exist_ok=True)
            temp = self.public_file.with_name(self.public_file.name + ".tmp")
            temp.write_text(text, encoding="utf-8")
            os.replace(temp, self.public_file)
            self.load_files()
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError) as exc:
            log.warning("node directory download failed: %s; keeping %s", exc, self.public_file)
            self._reload_after_failure()
