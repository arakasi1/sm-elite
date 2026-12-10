#!/usr/bin/env python3
"""Download DB-IP's free "IP to ASN Lite" database for SM-Elite's connection history.

Fork feature (ISP lookup). Run monthly by sm-elite-isp-update.timer, which is
installed disabled because it fetches from the internet. Saves the file where
the dashboard reads it (default /var/lib/sm-elite/dbip-asn-lite.mmdb; the
dashboard picks up a new copy without a restart). A failed or damaged download
keeps the copy already there. Only this file is fetched; no address is ever
sent anywhere.

The data is by DB-IP (https://db-ip.com), under CC BY 4.0.
"""

from __future__ import annotations

import argparse
import gzip
import http.client
import io
import os
import sys
import tempfile
import urllib.request
import zlib
from datetime import date
from pathlib import Path
from typing import Callable

URL = "https://download.db-ip.com/free/dbip-asn-lite-{month}.mmdb.gz"
DEST = Path("/var/lib/sm-elite/dbip-asn-lite.mmdb")
# The file is about 10 MB; anything far larger is not it.
MAX_BYTES = 100 * 1024 * 1024
TIMEOUT = 120
# Where MMDB metadata starts; readers look for it in the file's last 128 KiB.
MARKER = b"\xab\xcd\xefMaxMind.com"


def fetch(url: str) -> bytes:
    """Download ``url``, refusing anything over MAX_BYTES."""
    request = urllib.request.Request(url, headers={"User-Agent": "sm-elite-isp-update"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OSError("download is too large")
    return data


def months(today: date) -> list[str]:
    """This month's file, then last month's (a new month's file may not be out on its first days)."""
    last = date(today.year - 1, 12, 1) if today.month == 1 else date(today.year, today.month - 1, 1)
    return [f"{today:%Y-%m}", f"{last:%Y-%m}"]


def unpack(blob: bytes) -> bytes:
    """The database inside a downloaded ``.mmdb.gz``; ValueError when it isn't one."""
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OSError("database is too large")
    if MARKER not in data[-128 * 1024:]:
        raise ValueError("not a MaxMind DB file")
    return data


def readable(path: Path) -> bool:
    """Whether python3-maxminddb opens the file (true when it isn't installed: the marker check has to do)."""
    try:
        import maxminddb
    except ImportError:
        return True
    try:
        maxminddb.open_database(str(path)).close()
    except Exception as exc:  # noqa: BLE001 - the reader raises several types for a damaged file
        print(f"sm-elite-isp-update: downloaded file is unreadable: {exc}", file=sys.stderr)
        return False
    return True


def update(dest: Path, fetch: Callable[[str], bytes] = fetch, today: date | None = None) -> bool:
    """Replace ``dest`` with the newest database; on any failure leave it as it was."""
    for month in months(today or date.today()):
        url = URL.format(month=month)
        try:
            data = unpack(fetch(url))
        except (OSError, EOFError, ValueError, zlib.error, http.client.HTTPException) as exc:
            print(f"sm-elite-isp-update: {url}: {exc}", file=sys.stderr)
            continue
        handle, name = tempfile.mkstemp(prefix=".isp-", dir=dest.parent)
        tmp = Path(name)
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(data)
            # The dashboard runs as the same account, but the file is public data anyway.
            os.chmod(tmp, 0o644)
            if not readable(tmp):
                continue
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        print(f"sm-elite-isp-update: saved {month} to {dest}")
        return True
    return False


def main() -> int:
    """Update the database for the timer; exit status 1 when no download worked."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--dest", type=Path, default=DEST, help=f"where to save the database (default {DEST})")
    args = parser.parse_args()
    return 0 if update(args.dest) else 1


if __name__ == "__main__":
    sys.exit(main())
