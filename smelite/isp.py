"""ISP for connection sessions (fork feature) from an offline IP-to-ASN database.

Reads DB-IP's free "IP to ASN Lite" file (MMDB format, CC BY 4.0) with Debian's
python3-maxminddb. Addresses are looked up in that file only; none is ever sent
to an outside service. With no file, or without python3-maxminddb, every ISP is
blank. The file is opened again when it changes, so the monthly download (or a
copy dropped in by hand) is used without a restart.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Where the download timer saves the file, in the data folder ([sessions] isp_database changes it).
DEFAULT_NAME = "dbip-asn-lite.mmdb"


class IspLookup:
    """The network owner of an address, from the MMDB file at ``path``."""

    def __init__(self, path: Path | None):
        self.path = path
        self._reader: Any = None
        # (mtime, size, inode) of the file last opened, or None when there was none.
        self._stamp: tuple[int, int, int] | None = None
        self._said: set[str] = set()

    def available(self) -> bool:
        """Whether there is a database to look addresses up in."""
        return self._open() is not None

    def lookup(self, ip: str | None) -> str:
        """The ISP (AS organization, else AS number) for ``ip``; blank when unknown or unavailable."""
        ip = str(ip or "").strip()
        reader = self._open() if ip else None
        if reader is None:
            return ""
        try:
            record = reader.get(ip)
        except Exception:  # noqa: BLE001 - a bad address or file must never cost the session itself
            return ""
        if not isinstance(record, dict):
            return ""
        name = " ".join(str(record.get("autonomous_system_organization") or "").split())
        if name:
            return name
        number = record.get("autonomous_system_number")
        return f"AS{number}" if isinstance(number, int) else ""

    def _open(self) -> Any:
        if self.path is None:
            return None
        try:
            stat = os.stat(self.path)
        except OSError:
            self._close()
            self._stamp = None
            return None
        stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        if stamp == self._stamp:
            return self._reader
        self._close()
        self._stamp = stamp
        try:
            import maxminddb
        except ImportError:
            self._say("module", "connection history: ISP lookups need python3-maxminddb; ISPs stay blank")
            return None
        try:
            self._reader = maxminddb.open_database(str(self.path))
        except Exception as exc:  # noqa: BLE001 - the reader raises several types for a damaged file
            self._say(f"file {stamp}", "connection history: could not read the ISP database %s: %s", self.path, exc)
        return self._reader

    def _close(self) -> None:
        if self._reader is not None:
            try:
                self._reader.close()
            except Exception:  # noqa: BLE001
                pass
            self._reader = None

    def _say(self, key: str, message: str, *args: Any) -> None:
        if key not in self._said:
            self._said.add(key)
            log.warning(message, *args)
