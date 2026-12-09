"""Shared base for the SQLite files in the data folder."""

from __future__ import annotations

import errno
import os
import sqlite3
from pathlib import Path


class SQLiteStore:
    """One SQLite file. Subclasses create their tables in _init, which must be safe to run again.

    Symlink database paths are not supported: point the config at a real file
    under the data directory (never a relocated link).
    """

    tables: tuple[str, ...] = ()

    def __init__(self, path: Path):
        self.path = path
        if path.is_symlink() or str(path) == ":memory:":
            raise ValueError(f"{path} must be a regular on-disk file, not a symlink or :memory:")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Refuse a symlink under the service data dir (not world-writable), then
        # connect by path. Callers must not share one file across overlapping stores.
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.EEXIST} or path.is_symlink():
                raise ValueError(f"{path} must be a regular on-disk file, not a symlink") from exc
            raise ValueError(f"{path} could not be opened: {exc.strerror}") from exc
        try:
            if os.fstat(fd).st_uid == os.geteuid():
                os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        if path.is_symlink():
            raise ValueError(f"{path} must be a regular on-disk file, not a symlink")
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        self._db.close()

    def backup_to(self, path: Path) -> None:
        dest = sqlite3.connect(path)
        try:
            self._db.backup(dest)
        finally:
            dest.close()

    def restore_from(self, path: Path) -> None:
        """Replace every row with the contents of another copy of this file, then bring its schema up to date."""
        source = sqlite3.connect(path)
        try:
            source.backup(self._db)
        finally:
            source.close()
        self._init()
