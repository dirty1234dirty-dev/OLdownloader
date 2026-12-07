"""Speed metering and cooperative speed limiting.

Two mechanisms, both taken from the reference projects:

* ``SpeedMeter`` — Ghost-Downloader-3 ``app/services/speed_meter.py``: a plain
  byte counter ticked at 1 Hz, exposing ``waitForSpeedLimit`` so download
  workers *cooperatively* sleep instead of being throttled by a global lock.
* ``TokenBucket`` — Bili23-Downloader's shared limiter: smoother than a
  once-per-second sleep because it grants credits continuously.

``SpeedMeter`` is process-global (one for the whole app) and also produces the
history series the UI draws.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Deque

from ..signal import Signal

__all__ = ["SpeedMeter", "TokenBucket", "global_meter"]


class SpeedMeter:
    """Counts bytes and paces readers/writers against a limit.

    Two things here exist because a naive ``bytes / elapsed`` per tick
    oscillates badly on a real download:

    * **A monotonic tick loop, not a fresh timer per tick.** Scheduling a new
      ``threading.Timer`` every second accumulates drift, so one interval can
      be 0.7 s and the next 1.4 s; dividing by that gives a 2x swing on a
      perfectly steady transfer.
    * **EMA smoothing over the raw sample.** A multi-connection downloader
      delivers data in bursts (one worker finishes a range and reports it in a
      single write), so even correctly-timed ticks vary several-fold. The raw
      value is kept for the graph; ``speed`` reports the smoothed one, which is
      what a number labelled "MB/s" should show.
    """

    #: samples kept for the UI graph (seconds)
    HISTORY = 60

    #: Weight of the newest raw sample in the smoothed value. 0.35 settles in
    #: about three ticks — responsive enough to show a real stall, damped
    #: enough that a single bursty tick does not halve the reading.
    SMOOTHING = 0.35

    #: Signals are declared on the class; each instance gets its own.
    speedChanged = Signal()
    limitChanged = Signal()

    def __init__(self, *, limit_bps: float = 0.0, tick: float = 1.0) -> None:
        self._lock = threading.Lock()
        self._pending = 0
        self._bytes_this_tick = 0
        self._speed = 0.0
        self._raw = 0.0
        self._limit = float(limit_bps)
        self._tick = tick
        self._history: Deque[float] = deque(maxlen=self.HISTORY)
        self._event = asyncio.Event()
        self._started = time.monotonic()
        self._last_tick = self._started
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._closed = False

    # -- accounting --------------------------------------------------------- #

    def add(self, n: int) -> None:
        if n <= 0:
            return
        with self._lock:
            self._pending += n
            self._bytes_this_tick += n

    @property
    def speed(self) -> float:
        """Smoothed bytes per second — the number a UI should display."""
        with self._lock:
            return self._speed

    @property
    def raw_speed(self) -> float:
        """Last unsmoothed sample, for diagnostics and tests."""
        with self._lock:
            return self._raw

    @property
    def limit(self) -> float:
        """Bytes per second, 0 == unlimited."""
        with self._lock:
            return self._limit

    def set_limit(self, bps: float) -> None:
        with self._lock:
            self._limit = max(0.0, float(bps))
        # Wake sleepers so they re-evaluate the new limit immediately.
        self._event.set()
        self.limitChanged.emit(self._limit)

    def history(self) -> list[float]:
        with self._lock:
            return list(self._history)

    # -- pacing ------------------------------------------------------------- #

    async def wait_for_limit(self) -> None:
        """Sleep until the global speed limit allows another burst.

        Called after every write, exactly like gd3's
        ``speedMeter.waitForSpeedLimit``. Returns immediately when unlimited.
        """
        limit = self.limit
        if limit <= 0:
            return
        # Allow one 256 KiB burst before blocking, so small writes don't spin.
        allowance = max(limit * self._tick, 256 * 1024)
        while True:
            with self._lock:
                used = self._bytes_this_tick
            if used < allowance:
                return
            sleep_for = max(0.01, self._tick / 2)
            try:
                await asyncio.wait_for(self._event.wait(), timeout=sleep_for)
            except (asyncio.TimeoutError, TimeoutError):
                pass
            self._event.clear()
            if self.limit <= 0:
                return

    # -- ticking ------------------------------------------------------------ #

    def start(self) -> None:
        """Begin the 1 Hz tick. Safe to call more than once."""
        if self._thread is not None or self._closed:
            return
        self._stop.clear()
        thread = threading.Thread(target=self._tick_loop, name="speed-meter",
                                  daemon=True)
        self._thread = thread
        thread.start()

    def _tick_loop(self) -> None:
        """One long-lived thread, waking on a fixed monotonic cadence.

        A timer re-armed per tick drifts: each fire adds scheduling latency to
        the next deadline, so the intervals wander and ``bytes / elapsed``
        swings with them. Sleeping until an absolute next deadline keeps every
        interval at ``self._tick``.
        """
        next_at = time.monotonic() + self._tick
        while not self._stop.wait(max(0.0, next_at - time.monotonic())):
            if self._closed:
                return
            self._on_tick()
            next_at += self._tick
            # If the process was suspended (laptop lid, debugger break), do not
            # replay a burst of catch-up ticks: resynchronise instead.
            if next_at < time.monotonic() - self._tick:
                next_at = time.monotonic() + self._tick

    def _on_tick(self) -> None:
        if self._closed:
            return
        now = time.monotonic()
        elapsed = max(1e-6, now - self._last_tick)
        self._last_tick = now
        with self._lock:
            raw = self._bytes_this_tick / elapsed
            self._bytes_this_tick = 0
            # A zero sample means "nothing arrived", which is a real stall and
            # must pull the average down — but not straight to zero, or the
            # reading flickers on every quiet tick.
            self._raw = raw
            self._speed = (
                raw if self._speed <= 0
                else self._speed + (raw - self._speed) * self.SMOOTHING
            )
            if self._speed < 1.0:
                self._speed = 0.0
            self._history.append(self._speed)
        self._event.set()
        self.speedChanged.emit(self._speed)

    def stop(self) -> None:
        self._closed = True
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def reset(self) -> None:
        with self._lock:
            self._pending = 0
            self._bytes_this_tick = 0
            self._speed = 0.0
            self._raw = 0.0
            self._history.clear()


class TokenBucket:
    """Smooth rate limiter (Bili23-Downloader pattern).

    Unlike :class:`SleepThrottle`, credits accrue continuously, so a burst of
    small writes does not oscillate between "free" and "blocked for a second".
    """

    def __init__(self, rate_bps: float, *, burst: float | None = None) -> None:
        self.rate = max(0.0, float(rate_bps))
        self.capacity = burst if burst is not None else max(self.rate, 64 * 1024)
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def configure(self, rate_bps: float) -> None:
        with self._lock:
            self.rate = max(0.0, float(rate_bps))
            self.capacity = max(self.rate, 64 * 1024)

    def try_acquire(self, n: int) -> bool:
        if self.rate <= 0:
            return True
        with self._lock:
            now = time.monotonic()
            self._tokens = min(self.capacity, self._tokens + (now - self._updated) * self.rate)
            self._updated = now
            if self._tokens >= n:
                self._tokens -= n
                return True
            return False

    async def acquire(self, n: int) -> None:
        if self.rate <= 0:
            return
        while not self.try_acquire(n):
            with self._lock:
                deficit = n - self._tokens
                wait = deficit / self.rate if self.rate else 0.05
            await asyncio.sleep(min(max(wait, 0.005), 1.0))

    def when_ready(self, n: int) -> float:
        """Seconds until ``n`` bytes may be sent (0 when under budget)."""
        if self.rate <= 0:
            return 0.0
        with self._lock:
            deficit = n - self._tokens
            return max(0.0, deficit / self.rate)


# One meter for the whole process, mirroring gd3's singleton ``speedMeter``.
global_meter = SpeedMeter()
