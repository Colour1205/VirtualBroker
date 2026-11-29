"""Real-time simulated market: prices move every millisecond and one simulated minute lasts one real minute.

The price at any instant comes from a pluggable ``PriceModel`` (see price_models.py) and is a pure function of
time, so history, ticks and candles always agree.

A background ``TickEngine`` walks every millisecond and builds exact 1-minute candles from those ticks. Intraday
candles are grouped from the 1-minute candles; day, week, month and year candles are grouped from daily candles by
calendar. Minutes the engine never watched are read from the archive when it holds them (a pre-generator fills it in
the background, so switching charts never starts cold) and are otherwise estimated from the same price function.
"""
from __future__ import annotations

import sys
import threading
import time
from datetime import date
from decimal import Decimal
from functools import lru_cache

from backend.app.domain.quote import Quote
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.time import Time
from .price_models import MINUTE_MS, resolve_price_model
from .terminal_simulation import TerminalSimulation

HALF_SPREAD = Decimal("0.02")
DAY_SECONDS = 86_400
EPOCH_ORDINAL = 719_163  # date.toordinal() of 1970-01-01
LONG_INTERVALS = {"4h": 240, "1d": 1440, "1w": 10080, "1mo": 43200, "1y": 525600}  # nominal minutes
CALENDAR = ("1d", "1w", "1mo", "1y")  # grouped by calendar from daily candles
CHART_BARS = {"1m": 300, "5m": 300, "15m": 300, "30m": 300, "1h": 300, "4h": 120, "1d": 365, "1w": 260, "1mo": 120, "1y": 10}
PREGENERATED_STEP_MS = 30_000  # coarser sampling is enough for stored history and keeps the first fill quick


class LiveSimulation(TerminalSimulation):
    realtime = True
    intervals = {**TerminalSimulation.intervals, **LONG_INTERVALS}
    max_history_minutes = 30_000

    def __init__(self, now_ms=None, store=None, model=None, archive=None):
        self._now_ms = now_ms or (lambda: time.time_ns() // 1_000_000)
        self._closed: dict[str, dict[int, tuple]] = {}
        self._forming: dict[str, list] = {}
        self._cursor: dict[str, int] = {}
        self._store, self.archive = store, archive
        self.revision = 0  # moves whenever stored history grows, so open charts know to refresh
        self.interest: dict[str, tuple[float, str]] = {}  # symbol -> (when last viewed, "1m" or "1d"), to fill those first
        super().__init__(0)
        self.model = resolve_price_model(model)(
            bases=self.bases, start_time=self.start_time,
            minute_anchor=lambda symbol, minute: TerminalSimulation.price_at(self, symbol, minute))
        self._closed = {symbol: {} for symbol in self.securities}
        self._load_closed()

    # ---- clock ----
    @property
    def tick(self) -> int:
        """Index of the minute in progress, counted from ``start_time``."""
        return (self._now_ms() // 1000 - self.start_time) // 60

    @tick.setter
    def tick(self, _value) -> None:  # the base class assigns it; time is the wall clock here
        pass

    @property
    def clock(self) -> int:
        return self._now_ms() // 1000

    @property
    def completed_tick(self) -> int:
        return self.tick - 1

    def seek(self, tick: int) -> None:
        pass

    # ---- quotes ----
    def price_now(self, symbol: str) -> float:
        forming = self._forming.get(symbol)
        if forming is not None and forming[0] == self.tick:
            return forming[4]  # keeps the quote identical to the last tick the candles saw
        return self.model.price(symbol, self._now_ms())

    def price_at(self, symbol: str, minute: int) -> float:
        if minute >= self.tick:
            return self.price_now(symbol)
        return self.model.price(symbol, self.start_time * 1000 + minute * MINUTE_MS)

    def get_live_quote(self, symbol: str):
        sym = symbol.upper()
        if "bases" not in self.__dict__:  # base class is still deriving the starting prices
            return TerminalSimulation.get_live_quote(self, sym)
        if sym not in self.securities:
            return None
        price = self.price_now(sym)
        exact = Decimal(str(price))
        return Quote(symbol=sym, timestamp=Time(self._now_ms() * 1_000_000), last=Money(exact), bid=Money(exact - HALF_SPREAD),
                     ask=Money(exact + HALF_SPREAD), bid_size=Quantity(200), ask_size=Quantity(300), source=self.provider_name)

    def quotes(self) -> dict:
        out = {}
        for symbol in self.securities:
            price = self.price_now(symbol)
            out[symbol] = {"price": price, "bid": round(price - float(HALF_SPREAD), 2), "ask": round(price + float(HALF_SPREAD), 2)}
        return out

    # ---- minute candles ----
    def _estimate_minute(self, symbol: str, minute: int, step_ms: int) -> tuple:
        """(open, high, low, close, volume) for one minute, sampling the model every ``step_ms`` plus both ends."""
        start = self.start_time * 1000 + minute * MINUTE_MS
        first, last = self.model.price(symbol, start), self.model.price(symbol, start + MINUTE_MS - 1)
        samples = [self.model.price(symbol, start + o) for o in range(step_ms, MINUTE_MS, step_ms)]
        return first, max([first, last, *samples]), min([first, last, *samples]), last, self.model.minute_volume(symbol, minute)

    @lru_cache(maxsize=262144)
    def _analytic(self, symbol: str, minute: int) -> tuple:
        return self._estimate_minute(symbol, minute, self.model.analytic_step_ms)

    def pregenerate_minute(self, symbol: str, minute: int) -> dict:
        """A candle for the archive. Not cached in memory: the archive is the cache."""
        o, h, l, c, v = self._estimate_minute(symbol, minute, PREGENERATED_STEP_MS)
        return {"time": self.start_time + 60 * minute, "open": o, "high": h, "low": l, "close": c, "volume": v}

    def _minute(self, symbol: str, minute: int, stored: dict | None = None, estimate: bool = True) -> tuple | None:
        """Exact candle from live ticks, else the archive, else (when ``estimate``) an estimate from the price function."""
        exact = self._closed.get(symbol, {}).get(minute)
        if exact is not None:
            return exact
        forming = self._forming.get(symbol)
        if forming is not None and forming[0] == minute:
            return (forming[1], forming[2], forming[3], forming[4], round(forming[5]))
        if stored is not None and minute in stored:
            return stored[minute]
        return self._analytic(symbol, minute) if estimate else None

    def _minutes(self, symbol: str, first: int, last: int, estimate: bool = True) -> list[tuple | None]:
        """Candles for minutes first..last. The archive is asked once for the whole span."""
        stored = None
        if self.archive is not None and last >= first:
            rows = self.archive.bars(symbol, self.start_time + 60 * first, self.start_time + 60 * (last + 1), "1m")
            stored = {(r["time"] - self.start_time) // 60: (r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in rows}
        return [self._minute(symbol, m, stored, estimate) for m in range(first, last + 1)]

    # ---- intraday grouping (aligned to the epoch, so a 4 hour candle opens at 00:00, 04:00, ... UTC) ----
    def _align(self, minute: int, step: int) -> int:
        absolute = self.start_time // 60 + minute
        return absolute - absolute % step - self.start_time // 60

    @staticmethod
    def _group(time_label: int, rows: list[tuple]) -> dict:
        return {"time": time_label, "open": rows[0][0], "high": max(r[1] for r in rows),
                "low": min(r[2] for r in rows), "close": rows[-1][3], "volume": sum(r[4] for r in rows)}

    def _intraday(self, symbol: str, step: int, first_start: int, count: int, current: int, estimate: bool = True) -> list[dict]:
        rows = self._minutes(symbol, first_start, current, estimate)
        bars = []
        for i in range(count):
            available = [r for r in rows[i * step:(i + 1) * step] if r is not None]  # a gap in the data is just a gap
            if available:
                bars.append(self._group(self.start_time + 60 * (first_start + i * step), available))
        return bars

    # ---- calendar grouping (day, week, month, year) ----
    @staticmethod
    def _calendar_start(day: int, interval: str) -> int:
        if interval == "1d":
            return day
        d = date.fromordinal(EPOCH_ORDINAL + day)
        if interval == "1w":
            return day - d.weekday()  # weeks open on Monday
        first = date(d.year, d.month, 1) if interval == "1mo" else date(d.year, 1, 1)
        return first.toordinal() - EPOCH_ORDINAL

    @lru_cache(maxsize=262144)
    def _analytic_day(self, symbol: str, day: int) -> tuple:
        """A completed day estimated by sampling the model hourly; volume from every 15th minute."""
        start = day * DAY_SECONDS * 1000
        first, last = self.model.price(symbol, start), self.model.price(symbol, start + DAY_SECONDS * 1000 - 1)
        samples = [self.model.price(symbol, start + h * 3_600_000) for h in range(1, 24)]
        origin = (day * DAY_SECONDS - self.start_time) // 60
        volume = sum(self.model.minute_volume(symbol, origin + k) for k in range(0, 1440, 15)) * 15
        return first, max([first, last, *samples]), min([first, last, *samples]), last, volume

    def pregenerate_day(self, symbol: str, day: int) -> dict:
        o, h, l, c, v = self._analytic_day(symbol, day)
        return {"time": day * DAY_SECONDS, "open": o, "high": h, "low": l, "close": c, "volume": v}

    def _days(self, symbol: str, first: int, today: int, estimate: bool = True) -> dict[int, tuple]:
        """Daily candles for first..today. Today's comes from minute candles so it matches the intraday charts."""
        stored = {}
        if self.archive is not None and today > first:
            rows = self.archive.bars(symbol, first * DAY_SECONDS, today * DAY_SECONDS, "1d")
            stored = {r["time"] // DAY_SECONDS: (r["open"], r["high"], r["low"], r["close"], r["volume"]) for r in rows}
        out = {}
        for day in range(first, today):
            candle = stored.get(day) or (self._analytic_day(symbol, day) if estimate else None)
            if candle is not None:
                out[day] = candle
        begin = (today * DAY_SECONDS - self.start_time) // 60
        today_rows = [r for r in self._minutes(symbol, begin, self.tick, estimate) if r is not None]
        if today_rows:
            group = self._group(0, today_rows)
            out[today] = (group["open"], group["high"], group["low"], group["close"], group["volume"])
        return out

    def _calendar(self, symbol: str, interval: str, count: int, estimate: bool = True) -> list[dict]:
        today = self.clock // DAY_SECONDS
        starts = [self._calendar_start(today, interval)]
        while len(starts) < count:
            starts.append(self._calendar_start(starts[-1] - 1, interval))
        starts.reverse()
        days = self._days(symbol, starts[0], today, estimate)
        bars = []
        for i, first in enumerate(starts):
            last = starts[i + 1] - 1 if i + 1 < len(starts) else today
            rows = [days[d] for d in range(first, last + 1) if d in days]
            if rows:
                bars.append(self._group(first * DAY_SECONDS, rows))
        return bars

    # ---- the market feed interface ----
    def history(self, symbol: str, interval: str, count: int, end_tick: int | None = None, estimate: bool | None = None) -> list[dict]:
        """The last ``count`` candles up to now. The newest one is still forming.

        With an archive the answer is whatever is stored plus the live minutes, immediately, like a real market feed that
        sometimes has no data yet. Without one, gaps are estimated from the price function."""
        estimate = self.archive is None if estimate is None else estimate
        step = self.intervals[interval]
        if interval in CALENDAR:
            return self._calendar(symbol, interval, max(1, count), estimate)
        count = max(1, min(count, self.max_history_minutes // step))
        current = self.tick
        first_start = self._align(current, step) - (count - 1) * step
        return self._intraday(symbol, step, first_start, count, current, estimate)

    @staticmethod
    def chart_bars(interval: str) -> int:
        """How many candles the chart wants by default for this size."""
        return CHART_BARS[interval]

    def note_interest(self, symbol: str, interval: str) -> None:
        """Remember what is being viewed so the pre-generator fills that history first."""
        self.interest[symbol] = (time.time(), "1d" if interval in CALENDAR else "1m")

    def chart(self, symbol: str, interval: str, end_tick: int | None = None, count: int = 300) -> list[dict]:
        """What the chart shows by default for this candle size: a sensible span, not always 300 candles."""
        self.note_interest(symbol, interval)
        return self.history(symbol, interval, min(count, CHART_BARS[interval]), end_tick)

    def closed_history(self, symbol: str, interval: str, count: int) -> list[dict]:
        """Only finished candles, which is what a strategy should be shown."""
        return self.history(symbol, interval, count + 1, estimate=True)[:-1]  # a strategy always gets data

    def history_range(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[dict]:
        """Finished candles whose open time is in [start_ts, end_ts). Intraday sizes only."""
        if interval in CALENDAR:
            raise ValueError("Date ranges are available for candle sizes up to 4 hours")
        step, current = self.intervals[interval], self.tick
        first = self._align(-((-(start_ts - self.start_time)) // 60), step)
        if self.start_time + 60 * first < start_ts:
            first += step
        count = 0
        while self.start_time + 60 * (first + count * step) < end_ts and first + (count + 1) * step <= current:
            count += 1
        return self._intraday(symbol, step, first, count, current, True) if count else []  # background jobs always get data

    def bar_now(self, symbol: str, interval: str) -> dict | None:
        if interval in CALENDAR:
            bars = self.history(symbol, interval, 1)
            return bars[-1] if bars else None
        step, current = self.intervals[interval], self.tick
        start = self._align(current, step)
        rows = [r for r in self._minutes(symbol, start, current, self.archive is None) if r is not None]
        return self._group(self.start_time + 60 * start, rows) if rows else None

    # ---- the tick engine's work ----
    def _absorb(self, symbol: str, minute: int, price: float) -> None:
        forming = self._forming.get(symbol)
        if forming is None or forming[0] != minute:
            if forming is not None and forming[0] == minute - 1:
                self._finish(symbol, forming)
            forming = self._forming[symbol] = [minute, price, price, price, price, 0.0, self.model.minute_volume(symbol, minute) / MINUTE_MS]
        if price > forming[2]:
            forming[2] = price
        if price < forming[3]:
            forming[3] = price
        forming[4] = price
        forming[5] += forming[6]

    def _finish(self, symbol: str, forming: list) -> None:
        bar = (forming[1], forming[2], forming[3], forming[4], round(forming[5]))
        self._closed[symbol][forming[0]] = bar
        if self.archive is not None:  # exact candles replace any pre-generated estimate for the same minute
            self.archive.store(symbol, [{"time": self.start_time + 60 * forming[0], "open": bar[0], "high": bar[1], "low": bar[2],
                                         "close": bar[3], "volume": bar[4]}], "1m")
        elif self._store is not None:
            self._store.insert_one("sim_bars", {"_id": f"{self.model.name}:{symbol}:{forming[0]}", "model": self.model.name,
                                                "symbol": symbol, "minute": forming[0],
                                                "o": bar[0], "h": bar[1], "l": bar[2], "c": bar[3], "v": bar[4]})

    def _resync(self, symbol: str, now: int) -> None:
        """Rebuild the minute in progress (sampled every 100 ms) after a start or a long pause."""
        minute, offset = divmod(now - self.start_time * 1000, MINUTE_MS)
        start = self.start_time * 1000 + minute * MINUTE_MS
        prices = [self.model.price(symbol, start + o) for o in range(0, offset, 100)] + [self.model.price(symbol, now)]
        per_ms = self.model.minute_volume(symbol, minute) / MINUTE_MS
        self._forming[symbol] = [minute, prices[0], max(prices), min(prices), prices[-1], per_ms * offset, per_ms]
        self._cursor[symbol] = now + 1

    def pump(self, max_catchup_ms: int = 3000) -> None:
        """Generate every millisecond tick up to now for every symbol."""
        now = self._now_ms()
        for symbol in self.securities:
            cursor = self._cursor.get(symbol)
            if cursor is None or now - cursor > max_catchup_ms:
                self._resync(symbol, now)
            elif cursor <= now:
                for _, minute, price in self.model.ticks(symbol, cursor, now):
                    self._absorb(symbol, minute, price)
                self._cursor[symbol] = now + 1

    def _load_closed(self) -> None:
        if self._store is None or self.archive is not None:
            return
        for doc in self._store.find("sim_bars"):
            # Candles recorded before models were tagged came from the original generator. Never mix generators:
            # a candle from another model would sit next to this model's prices as a visible jump.
            if doc.get("model", "bridged_noise") == self.model.name and doc["symbol"] in self._closed:
                self._closed[doc["symbol"]][doc["minute"]] = (doc["o"], doc["h"], doc["l"], doc["c"], doc["v"])


class TickEngine(threading.Thread):
    """Runs ``pump`` continuously so every millisecond of the simulated market is generated."""

    def __init__(self, simulation: LiveSimulation, interval: float = 0.002):
        super().__init__(daemon=True, name="tick-engine")
        self.simulation, self.interval, self.stop_event = simulation, interval, threading.Event()

    def run(self) -> None:
        reported = None
        while not self.stop_event.wait(self.interval):
            try:
                self.simulation.pump()
            except Exception as exc:  # keep generating through a one-off failure, but say what happened once
                if repr(exc) != reported:
                    reported = repr(exc)
                    print(f"Tick engine error: {reported}", file=sys.stderr, flush=True)
