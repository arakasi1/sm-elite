"""One AMI session per Asterisk host.

Commands are serialized on the connection. The caller owns reconnects.
Login turns events off; status is polled, which matches how app_rpt exposes
XStat and SawStat today.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any


class AmiError(Exception):
    """The manager connection failed or rejected a command."""


class AmiNotSent(AmiError):
    """No connection, so the command never reached Asterisk."""


class AmiDown(AmiNotSent):
    """The host failed to connect a moment ago and is not being retried yet."""


class AmiClient:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self._buffer = b""
        self.alive = True

    @classmethod
    async def connect(
        cls, host: str, port: int, user: str, password: str, timeout: float = 8.0, events: str = "off",
    ) -> AmiClient:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        except (OSError, asyncio.TimeoutError) as exc:
            raise AmiError(f"AMI connect failed for {host}:{port}") from exc
        client = cls(reader, writer)
        try:
            banner = await client._read_until(b"\n", timeout)
        except (OSError, asyncio.TimeoutError, AmiError) as exc:
            await client.close()
            raise AmiError("AMI banner was not received") from exc
        if not banner.startswith("Asterisk Call Manager"):
            await client.close()
            raise AmiError("the remote port is not Asterisk Manager")
        response = await client.request([
            "ACTION: Login",
            f"Username: {user}",
            f"Secret: {password}",
            # Fork feature (exact key-ups): the key event listener logs in with "call".
            f"Events: {events}",
        ])
        if "response: success" not in response.lower():
            await client.close()
            raise AmiError("AMI login was rejected")
        return client

    async def request(self, lines: list[str], timeout: float = 8.0) -> str:
        if not self.alive:
            raise AmiError("AMI connection is closed")
        if any("\r" in line or "\n" in line for line in lines):
            raise ValueError("AMI header contains a line break")
        action_id = str(uuid.uuid4())
        payload = "\r\n".join([*lines, f"ActionID: {action_id}", "", ""])
        self.writer.write(payload.encode())
        try:
            await asyncio.wait_for(self.writer.drain(), timeout)
            raw = await self._read_message(timeout)
        except (OSError, asyncio.TimeoutError, ConnectionError) as exc:
            self.alive = False
            raise AmiError("AMI connection dropped") from exc
        # Classic manager "Response: Follows" keeps the command body in the
        # next packet. Pull it in when this packet has no Conn/Output lines.
        lowered = raw.lower()
        if "response: follows" in lowered and "conn:" not in lowered and "output:" not in lowered:
            try:
                raw = raw + "\r\n" + await self._read_message(timeout)
            except (OSError, asyncio.TimeoutError, ConnectionError) as exc:
                self.alive = False
                raise AmiError("AMI connection dropped") from exc
        return raw

    async def command(self, command: str, timeout: float = 8.0) -> str:
        return await self.request(["ACTION: Command", f"Command: {command}"], timeout)

    async def rpt_status(self, node: str, which: str) -> str:
        return await self.request([
            "ACTION: RptStatus",
            f"COMMAND: {which}",
            f"NODE: {node}",
        ])

    # Fork feature (exact key-ups).
    async def read(self, timeout: float) -> str:
        """The next message, asked for or not (events): for the key event listener's session."""
        return await self._read_message(timeout)

    def abort(self) -> None:
        """Drop the connection now, without a logoff or waiting."""
        self.alive = False
        self.writer.transport.abort()

    async def close(self) -> None:
        self.alive = False
        try:
            self.writer.write(b"ACTION: Logoff\r\n\r\n")
            await self.writer.drain()
        except (OSError, ConnectionError):
            pass
        self.writer.close()
        try:
            await self.writer.wait_closed()
        except (OSError, ConnectionError):
            pass

    async def _read_until(self, marker: bytes, timeout: float) -> str:
        while marker not in self._buffer:
            chunk = await asyncio.wait_for(self.reader.read(4096), timeout)
            if not chunk:
                raise AmiError("AMI closed the connection")
            self._buffer += chunk
            if len(self._buffer) > 1_000_000:
                raise AmiError("AMI response is too large")
        index = self._buffer.index(marker) + len(marker)
        raw = self._buffer[:index]
        self._buffer = self._buffer[index:]
        return raw.decode("utf-8", "replace")

    async def _read_message(self, timeout: float) -> str:
        while b"\r\n\r\n" not in self._buffer and b"\n\n" not in self._buffer:
            chunk = await asyncio.wait_for(self.reader.read(4096), timeout)
            if not chunk:
                raise AmiError("AMI closed the connection")
            self._buffer += chunk
            if len(self._buffer) > 1_000_000:
                raise AmiError("AMI response is too large")
        if b"\r\n\r\n" in self._buffer:
            marker = b"\r\n\r\n"
        else:
            marker = b"\n\n"
        index = self._buffer.index(marker) + len(marker)
        raw = self._buffer[:index]
        self._buffer = self._buffer[index:]
        return raw.decode("utf-8", "replace")


RETRY_AFTER = 15.0


class AmiPool:
    """Reuse one logged-in session per host. A lock keeps commands in order.

    After a failed connect the host is left alone for ``retry_after`` seconds,
    so one unreachable Asterisk does not hold up every poll with a timeout.
    """

    def __init__(self, retry_after: float = RETRY_AFTER):
        self._clients: dict[tuple, AmiClient] = {}
        self._locks: dict[tuple, asyncio.Lock] = {}
        self._down: dict[tuple, float] = {}
        self.retry_after = retry_after

    @staticmethod
    def key(host: dict[str, Any]) -> tuple:
        return (host["host"], int(host["port"]), host["user"])

    def _lock(self, key: tuple) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def call(self, host: dict[str, Any], builder) -> str:
        key = self.key(host)
        async with self._lock(key):
            client = self._clients.get(key)
            if client is None or not client.alive:
                failed_at = self._down.get(key)
                if failed_at is not None and time.monotonic() - failed_at < self.retry_after:
                    raise AmiDown(f"AMI at {host['host']}:{host['port']} is down; retrying shortly")
                try:
                    client = await AmiClient.connect(host["host"], int(host["port"]), host["user"], host["password"])
                except AmiError as exc:
                    self._down[key] = time.monotonic()
                    raise AmiNotSent(str(exc)) from exc
                self._down.pop(key, None)
                self._clients[key] = client
            try:
                return await builder(client)
            except AmiError:
                self._clients.pop(key, None)
                await client.close()
                raise
            except BaseException:
                # Cancelled or failed mid-request: a reply may still be on its
                # way, and the next request would take it for its own.
                self._clients.pop(key, None)
                client.abort()
                raise

    async def close(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            await client.close()
