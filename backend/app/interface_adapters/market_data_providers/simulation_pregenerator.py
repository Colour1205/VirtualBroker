"""Fills the archive with the simulated market's history in the background, newest first, so a chart or a backtest
never has to generate it on demand. It stores minute candles for the recent past and daily candles for years back, and
only generates what the archive is missing, so after the first run it has almost nothing to do."""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable

from .live_simulation import DAY_SECONDS, LiveSimulation


class SimulationPregenerator(threading.Thread):
    def __init__(self, feed: LiveSimulation, archive, symbols: Callable[[], list[str]], *, minute_days: int = 14,
                 daily_days: int = 3650, pause: float = 0.002, idle_seconds: float = 30.0, start_delay: float = 2.0,
                 yield_factor: float = 2.0):
        super().__init__(daemon=True, name="simulation-pregenerator")
        self.feed, self.archive, self.symbols = feed, archive, symbols
        self.minute_days, self.daily_days, self.pause, self.idle_seconds = minute_days, daily_days, pause, idle_seconds
        self.start_delay, self.yield_factor = start_delay, yield_factor  # after working for t seconds, rest for t * yield_factor
        self.stop_event = threading.Event()
        self.generated = {"1m": 0, "1d": 0}
        self._complete: set = set()  # finished chunks of the past never need checking again

    # ---- one unit of work ----
    def _minute_chunk(self, symbol: str, day: int) -> int:
        """Generate the missing minutes of one UTC day (or the part of it that has finished). Returns how many."""
        feed = self.feed
        first = (day * DAY_SECONDS - feed.start_time) // 60  # may be negative: the price function covers time before the origin
        last = min(((day + 1) * DAY_SECONDS - feed.start_time) // 60 - 1, feed.completed_tick)
        if last < first:
            return 0
        have = {r["time"] for r in self.archive.bars(symbol, feed.start_time + 60 * first, feed.start_time + 60 * (last + 1), "1m")}
        missing = [m for m in range(first, last + 1) if feed.start_time + 60 * m not in have]
        if missing:
            self.archive.store(symbol, [feed.pregenerate_minute(symbol, m) for m in missing], "1m")
            feed.revision += 1
        return len(missing)

    def _daily_chunk(self, symbol: str, first_day: int, last_day: int) -> int:
        """Generate the missing completed days in [first_day, last_day]. Returns how many."""
        feed = self.feed
        have = {r["time"] // DAY_SECONDS for r in self.archive.bars(symbol, first_day * DAY_SECONDS, (last_day + 1) * DAY_SECONDS, "1d")}
        missing = [d for d in range(first_day, last_day + 1) if d not in have]
        if missing:
            self.archive.store(symbol, [feed.pregenerate_day(symbol, d) for d in missing], "1d")
            feed.revision += 1
        return len(missing)

    def plan(self):
        """Yield units of work, newest first: recent minutes for every symbol, then daily candles for years."""
        today = self.feed.clock // DAY_SECONDS
        step, known = 120, self.symbols()
        # What the user is looking at comes first, most recent view first, so switching to it fills in within seconds.
        for symbol, (_, kind) in sorted(self.feed.interest.items(), key=lambda item: -item[1][0]):
            if symbol not in known:
                continue
            if kind == "1m":
                for back in range(self.minute_days + 1):
                    yield "1m", symbol, today - back, today - back
            else:
                for back in range(0, self.daily_days, step):
                    last = today - 1 - back
                    yield "1d", symbol, max(0, last - step + 1, today - self.daily_days), last
        for back in range(self.minute_days + 1):
            for symbol in known:
                yield "1m", symbol, today - back, today - back
        for back in range(0, self.daily_days, step):
            last = today - 1 - back
            for symbol in known:
                yield "1d", symbol, max(0, last - step + 1, today - self.daily_days), last

    def step(self) -> int:
        """Do all missing work found in the next planned unit that has any. Returns candles generated (0 when idle)."""
        today = self.feed.clock // DAY_SECONDS
        for kind, symbol, first, last in self.plan():
            if self.stop_event.is_set():
                return 0
            key = (kind, symbol, first, last)
            if key in self._complete:
                continue
            made = self._minute_chunk(symbol, first) if kind == "1m" else self._daily_chunk(symbol, first, last)
            if made:
                self.generated[kind] += made
                return made
            if last < today:  # a day that has ended and is full stays full
                self._complete.add(key)
        return 0

    def status(self) -> dict:
        """How much has been generated so far this run, and what is stored."""
        return {"generated": dict(self.generated),
                "stored": {symbol: {"1m": self.archive.count(symbol, "1m"), "1d": self.archive.count(symbol, "1d")}
                           for symbol in self.symbols()}}

    def run(self) -> None:
        reported = None
        self.stop_event.wait(self.start_delay)
        while not self.stop_event.is_set():
            started = time.perf_counter()
            try:
                made = self.step()
            except Exception as exc:  # a failed chunk must not end generation for the rest
                made = 0
                if repr(exc) != reported:
                    reported = repr(exc)
                    print(f"Pre-generation error: {reported}", file=sys.stderr, flush=True)
            # Busy: yield the processor briefly so charts stay responsive. Idle: look again later for new minutes.
            worked = time.perf_counter() - started
            # Charts and the order ticket matter more than finishing early, so this thread works about a third of the
            # time at most. The web server shares one interpreter lock with it.
            self.stop_event.wait(max(self.pause, worked * self.yield_factor) if made else self.idle_seconds)
