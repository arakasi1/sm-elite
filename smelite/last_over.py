"""Fork feature (not since joining): when a node's last over on a hub ended, from Last heard.

app_rpt's link timers start when a link joins, so a link with no over since
then reads the same whether its node talked on the hub an hour ago or never
did. The hub cards tell the two apart with the time of the node's last stored
over on that hub. Each (hub, node) pair is read from the store once, when the
live view first asks, then kept current from the key-ups the engine stores, so
polls never wait on the database. A pair is forgotten when the hub's poll no
longer lists the link, so only live links are kept.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Any

from .history import LOCAL, HistoryStore, Keyup


class LastOvers:
    """The end of each node's last stored over on each hub: ``lookup(hub, node)``, or None when there is none."""

    def __init__(self, history: HistoryStore | None):
        self.history = history
        self._known: dict[tuple[str, str], float | None] = {}

    def lookup(self, hub: str, node: str) -> float | None:
        key = (hub, node)
        if key not in self._known:
            if self.history is None:
                return None
            try:
                self._known[key] = self.history.last_over(hub, node)
            except sqlite3.Error:
                return None
        return self._known[key]

    def seen(self, snapshot: dict[str, Any]) -> None:
        """A poll of a hub: forget the pairs for links it no longer lists."""
        hub = str(snapshot.get("node"))
        links = {str(conn.get("node")) for conn in snapshot.get("conns") or []}
        for key in [key for key in self._known if key[0] == hub and key[1] not in links]:
            del self._known[key]

    def stored(self, keyups: Iterable[Keyup]) -> None:
        """Key-ups just stored: a pair already read moves to the newest end; others are read when asked."""
        for keyup in keyups:
            key = (keyup.node, keyup.source)
            if keyup.source != LOCAL and keyup.ended is not None and key in self._known:
                self._known[key] = max(self._known[key] or 0.0, keyup.ended)

    def clear(self) -> None:
        """Forget every pair, after a settings restore replaced Last heard."""
        self._known.clear()
