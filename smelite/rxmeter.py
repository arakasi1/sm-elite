"""RX level meter (fork feature): a repeater's receive audio level while its RX is keyed.

chan_usbradio and chan_simpleusb print one line of receive audio statistics
for item Y of their tune menu, and change nothing::

    RxAudioStats: Pk  -2.1  Avg Pwr -32  Min -60  Max -12  dBFS  ClipCnt 0

The figures cover the last second of ADC input, before the driver's DSP
(``res_usbradio.c``, ``ast_radio_print_audio_stats``):
- Pk: the peak sample.
- Avg Pwr: the average power of the 20 ms frames.
- Min and Max: the quietest and loudest of those frames.
- ClipCnt: the clipped samples in that second, not a running total.

Silence reads -96. The command names no node: it reads the driver's active
USB device.

``RxMeter`` asks a repeater for that line several times a second while polls
see its RX keyed and a page watches it, on connections of its own, so the
meter never slows a poll. Each reading it publishes carries its key-up's floor
(see ``RxMeter._run``). A reply without the line (``allstar-ami-gate`` with
``[rx_audio_stats]`` off, a command the node doesn't have, no USB device) is a
normal answer. It is logged once and the node isn't asked again for
REFUSED_RETRY. A dropped connection is held off for DOWN_RETRY without a log
line, since the poll already reports a node that is down.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple

from .ami import AmiClient, AmiError, AmiPool

log = logging.getLogger(__name__)

# The exact commands, by driver: allstar-ami-gate passes only these (lowercase y waits for input).
# The keys are config.RX_METER_DRIVERS (a test keeps them in step).
COMMANDS = {"usbradio": "radio tune menu-support Y", "simpleusb": "susb tune menu-support Y"}

# Seconds between requests (about 5 a second); one is in flight at a time.
INTERVAL = 0.2
# A request waits at most this long; the driver answers at once.
TIMEOUT = 1.0
# Readings from a key-up's first second aren't shown: the driver's window still holds the squelch noise
# from before the carrier came up, which reads hot with a peak near 0 dBFS (seen live on a usbradio repeater).
SETTLE = 1.0
# Each reading waits this long before it is shown, and the ones still waiting when RX drops are thrown
# away: between the carrier dropping and a poll seeing RX off (a 0.4 s poll plus its reply), the window
# fills with squelch noise again, which flashed the peak near 0 dBFS at every unkey.
HOLD = 0.5
# With no poll reporting RX keyed for this long, the meter stops by itself.
STALE = 3.0
# The driver's reading for digital silence (no input at all): never a carrier floor.
SILENCE = -96.0
# How long a node that answered without the line, or didn't answer, is left alone.
REFUSED_RETRY = 300.0
DOWN_RETRY = 30.0

_NUMBER = r"(-?\d+(?:\.\d+)?)"
_LINE = re.compile(
    rf"RxAudioStats:\s*Pk\s+{_NUMBER}\s+Avg Pwr\s+{_NUMBER}\s+Min\s+{_NUMBER}\s+Max\s+{_NUMBER}\s+dBFS\s+ClipCnt\s+(\d+)"
)

Publish = Callable[[str, "dict[str, Any] | None"], Awaitable[None]]
Ask = Callable[[str, "dict[str, Any] | None", str], Awaitable[str]]


class RxLevel(NamedTuple):
    """One RxAudioStats reading, in dBFS, and the clipped samples in its second."""

    peak: float
    avg: float
    low: float
    high: float
    clips: int

    def payload(self, floor: float | None) -> dict[str, Any]:
        """The reading as the page gets it, with its key-up's carrier floor (None until one is known)."""
        return {"peak": self.peak, "avg": self.avg, "min": self.low, "max": self.high, "clips": self.clips,
                "floor": floor}


def parse_rx_stats(raw: str) -> RxLevel | None:
    """The reading in a reply, or None when it holds no RxAudioStats line (a refusal, an unknown command)."""
    match = _LINE.search(raw)
    if not match:
        return None
    peak, avg, low, high, clips = match.groups()
    return RxLevel(float(peak), float(avg), float(low), float(high), int(clips))


class RxMeter:
    """Polls each metered repeater's RxAudioStats while it is keyed, and publishes each reading.

    The engine calls ``update`` after every poll of a metered repeater. While
    the updates say it is keyed, one loop per node asks every INTERVAL and
    publishes each reading. Once they stop saying so, or stop coming for
    STALE, the loop ends and publishes None, so the tile clears.
    """

    def __init__(
        self,
        publish: Publish,
        ask: Ask | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.publish = publish
        self.clock = clock
        self.sleep = sleep
        self.pool = AmiPool()
        self._ask = ask or self._ask_ami
        # The loops in flight, by node.
        self.running: dict[str, asyncio.Task] = {}
        # When a poll last saw each node keyed; a node missing here is to stop.
        self._keyed: dict[str, float] = {}
        # Nodes left alone until then, after a refusal or a failure.
        self._held: dict[str, float] = {}
        self._refused: set[str] = set()

    def update(self, node: str, login: dict[str, Any] | None, command: str, keyed: bool) -> None:
        """A poll's news: whether ``node``'s RX is keyed (and a page watches it). Never waits."""
        if not keyed:
            self._keyed.pop(node, None)
            return
        now = self.clock()
        self._keyed[node] = now
        if node in self.running or now < self._held.get(node, 0.0):
            return
        task = asyncio.create_task(self._run(node, login, command), name=f"rx meter {node}")
        self.running[node] = task
        task.add_done_callback(lambda done: self._done(node, done))

    async def close(self) -> None:
        """Stop the loops and close the meter's connections."""
        tasks = list(self.running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.pool.close()

    def _done(self, node: str, task: asyncio.Task) -> None:
        if self.running.get(node) is task:
            del self.running[node]
        if not task.cancelled() and task.exception() is not None:
            # Held off like a dropped connection, so the next poll doesn't start (and log) it again at once.
            self._held[node] = self.clock() + DOWN_RETRY
            log.error("RX meter: reading %s failed", node, exc_info=task.exception())

    def _wanted(self, node: str) -> bool:
        seen = self._keyed.get(node)
        return seen is not None and self.clock() - seen <= STALE

    async def _run(self, node: str, login: dict[str, Any] | None, command: str) -> None:
        shown = False
        cancelled = False
        began = self.clock()
        # Readings past SETTLE, with when each was taken, waiting out HOLD.
        waiting: deque[tuple[float, RxLevel]] = deque()
        # The carrier floor: the quietest frame (Min) of the key-up so far, readings still waiting out HOLD
        # included. The driver measures before its DSP, so the carrier alone (CTCSS tone and noise) sets it,
        # and it holds through speech, whose gaps are longer than a frame. The page draws the loudest frame
        # (Max) from there up to 0 dBFS, so voice shows as its rise above the carrier.
        floor: float | None = None
        try:
            while self._wanted(node):
                started = self.clock()
                try:
                    raw = await self._ask(node, login, command)
                except AmiError:
                    self._held[node] = self.clock() + DOWN_RETRY
                    return
                level = parse_rx_stats(raw)
                if level is None:
                    self._held[node] = self.clock() + REFUSED_RETRY
                    if node not in self._refused:
                        self._refused.add(node)
                        log.info("RX meter: %s answered %r without RxAudioStats; asking again in %.0f minutes",
                                 node, command, REFUSED_RETRY / 60)
                    return
                if node in self._refused:
                    self._refused.discard(node)
                    log.info("RX meter: %s answers %r again", node, command)
                taken = self.clock()
                if taken - began >= SETTLE:
                    waiting.append((taken, level))
                    if level.low > SILENCE:
                        floor = level.low if floor is None else min(floor, level.low)
                while waiting and self.clock() - waiting[0][0] >= HOLD:
                    await self.publish(node, waiting.popleft()[1].payload(floor))
                    shown = True
                await self.sleep(max(0.0, INTERVAL - (self.clock() - started)))
        except asyncio.CancelledError:
            # Only close() cancels, and the pages are going too: no clear to send.
            cancelled = True
            raise
        finally:
            if shown and not cancelled:
                await self.publish(node, None)

    async def _ask_ami(self, node: str, login: dict[str, Any] | None, command: str) -> str:
        if login is None:
            raise AmiError("node has no AMI login")

        async def read(client: AmiClient) -> str:
            return await client.command(command, timeout=TIMEOUT)

        return await self.pool.call(login, read)
