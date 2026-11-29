"""Real IBKR market data shaped like TerminalSimulation, so the terminal and strategies need no changes."""
from __future__ import annotations

import math
from datetime import date, datetime, timezone
import re
import threading
import time
from collections.abc import Mapping
from typing import Any, Callable, Iterator, Optional

from backend.app.data_access.document_store_interface import DocumentStoreInterface
from backend.app.domain.quote import Quote
from backend.app.domain.security import Security
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.time import Time
from backend.app.use_cases.bar_archive_interface import BarArchiveInterface
from backend.app.use_cases.candle_aggregation import aggregate

SYMBOL_PATTERN = r"[A-Z][A-Z0-9.\-]{0,9}"
DEFAULT_WATCHLIST = (
    ("NVDA", "NVIDIA", "NASDAQ"), ("AAPL", "Apple", "NASDAQ"), ("MSFT", "Microsoft", "NASDAQ"),
    ("AMD", "Advanced Micro Devices", "NASDAQ"), ("AMZN", "Amazon", "NASDAQ"),
    ("GOOGL", "Alphabet Class A", "NASDAQ"), ("META", "Meta Platforms", "NASDAQ"),
    ("TSLA", "Tesla", "NASDAQ"), ("JPM", "JPMorgan Chase", "NYSE"), ("DIS", "Walt Disney", "NYSE"),
    ("SPY", "SPDR S&P 500 ETF Trust", "NYSE Arca"),
)
BAR_SIZES = {"1m": "1 min", "5m": "5 mins", "15m": "15 mins", "30m": "30 mins", "1h": "1 hour", "4h": "4 hours",
             "1d": "1 day", "1w": "1 week", "1mo": "1 month", "1y": "1 month"}  # IBKR has no yearly bar; years are built from months
SAVED = ("5m", "15m", "30m", "1h", "4h")  # kept as IBKR sent them; 1m has its own archive and 1d its own path
LONG = ("1d", "1w", "1mo", "1y")  # asked of IBKR directly in daily-or-longer bars, using regular trading hours
CHART_BARS = {"1m": 1000, "5m": 1500, "15m": 1500, "30m": 1500, "1h": 1500, "4h": 600, "1d": 1000, "1w": 520, "1mo": 240, "1y": 30}
LONG_CAP = 8000  # most daily-or-longer candles one request will ask for
WATCHLIST_LIMIT = 30
QUOTE_WAIT_STEPS = 30  # x 0.1 s on the IB thread
HISTORY_TTL = 20  # IBKR rejects identical history requests inside 15 s
REFERENCE_TTL = 300  # the watchlist sparkline needs no fresher data and IBKR paces history at 60 per 10 min
NEGATIVE_TTL = 60
NO_DATA_TTL = 30  # after a symbol returns no price, do not wait for it again for this long
SESSION_MINUTES = 960  # 04:00-20:00 ET extended hours


def valid_symbol(symbol: Any) -> Optional[str]:
    """The normalized symbol, or None when it could not be a US ticker; checked before any IB call."""
    if not isinstance(symbol, str):
        return None
    cleaned = symbol.strip().upper()
    return cleaned if re.fullmatch(SYMBOL_PATTERN, cleaned) else None


RANGE_CHUNK_DAYS = {"1m": 2, "5m": 7, "15m": 14, "30m": 30, "1h": 30, "4h": 60}  # days IBKR will return per request
RANGE_PAUSE = 0.25


def _usable(value: Any) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def history_duration(count: int, step: int) -> str:
    """IBKR durationStr covering ``count`` bars of ``step`` minutes, padded for weekends and holidays."""
    days = math.ceil(count * step / SESSION_MINUTES)
    days = math.ceil(days * 7 / 5) + 1
    if days <= 30:
        return f"{days} D"
    months = math.ceil(days / 30)
    return f"{months} M" if months <= 12 else "1 Y"


def long_duration(interval: str, count: int) -> str:
    """IBKR durationStr for ``count`` daily, weekly, monthly or yearly candles (yearly ones are built from months)."""
    if interval == "1d":
        days = math.ceil(count * 7 / 5) + 3  # weekends and holidays
        return f"{days} D" if days <= 365 else f"{math.ceil(days / 365)} Y"
    if interval == "1w":
        days = count * 7 + 14
        return f"{math.ceil(days / 7)} W" if days <= 365 else f"{math.ceil(days / 365)} Y"
    if interval == "1mo":
        months = count + 2
        return f"{months} M" if months <= 12 else f"{math.ceil(months / 12)} Y"
    return f"{count + 1} Y"  # "1y": one extra year so the earliest year is whole


def to_years(months: list[dict]) -> list[dict]:
    """Group monthly candles into calendar years (UTC)."""
    years: dict[int, list[dict]] = {}
    for bar in months:
        years.setdefault(datetime.fromtimestamp(bar["time"], tz=timezone.utc).year, []).append(bar)
    return [{"time": int(datetime(year, 1, 1, tzinfo=timezone.utc).timestamp()), "open": rows[0]["open"],
             "high": max(r["high"] for r in rows), "low": min(r["low"] for r in rows), "close": rows[-1]["close"],
             "volume": sum(r["volume"] for r in rows)} for year, rows in sorted(years.items())]


class SecurityBook(Mapping):
    """Mapping view of tradable symbols; membership lazily qualifies the symbol with IBKR."""

    def __init__(self, feed: IbkrFeed):
        self._feed = feed

    def __contains__(self, symbol: object) -> bool:
        return self._feed.security(symbol) is not None

    def __getitem__(self, symbol: str) -> Security:
        security = self._feed.security(symbol)
        if security is None:
            raise KeyError(symbol)
        return security

    def __iter__(self) -> Iterator[str]:
        return iter(list(self._feed.known))

    def __len__(self) -> int:
        return len(self._feed.known)


class IbkrFeed:
    """Drop-in for TerminalSimulation backed by live IBKR data; all ib calls run on the gateway thread."""

    intervals = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440, "1w": 10080, "1mo": 43200, "1y": 525600}
    realtime = True  # prices arrive on their own
    pause = staticmethod(time.sleep)  # replaced in tests so they never wait
    max_history_minutes = 150_000

    def __init__(self, gateway: Any, store: DocumentStoreInterface, module: Any = None,
                 archive: Optional[BarArchiveInterface] = None, last_close_fallback: bool = False):
        self.gateway = gateway
        self._short: dict[tuple, bool] = {}  # (symbol, size) -> the archive already reaches the market's first candle
        self._daily_full: dict[str, bool] = {}  # symbol -> the daily archive reaches back to the market's first candle
        self.last_close_fallback = last_close_fallback  # simulated (paper) trading may price off the last candle when no tick arrives
        self._warming: Optional[threading.Thread] = None
        self._closes: dict[str, tuple[float, float]] = {}  # symbol -> (price, fetched at)
        self.store = store
        self.archive = archive  # when set, history_range is served from it and only the missing edges are fetched
        self._probed: dict[str, list[int]] = {}  # symbol -> [lowest, highest] time already asked of IBKR this run
        self._module = module
        self.now: Callable[[], float] = time.time
        self.start_time = int(self.now())
        self.known: dict[str, Security] = {}
        self.securities = SecurityBook(self)
        self._contracts: dict[str, Any] = {}
        self._missing: dict[str, float] = {}
        self._no_data: dict[str, float] = {}
        self._tickers: dict[str, Any] = {}
        self._history: dict[tuple, tuple[float, list[dict]]] = {}
        self._reference: dict[str, tuple[float, Optional[list[float]]]] = {}
        self._lock = threading.RLock()
        self._symbols = self._merge_watchlist(self._saved_watchlist()[0])

    @property
    def symbols(self) -> list[str]:
        """The current watchlist, which is also what the history backfiller keeps archived."""
        return list(self._symbols)

    @property
    def clock(self) -> int:
        return int(self.now())

    @property
    def tick(self) -> int:
        """Last completed minute index; the runner evaluates a step when (tick + 1) % step == 0."""
        return self.clock // 60 - 1

    def _mod(self) -> Any:
        return self._module or self.gateway.module

    def _normalize(self, symbol: Any) -> str:
        cleaned = valid_symbol(symbol)
        if cleaned is None:
            raise ValueError(f"Invalid symbol {symbol!r}")
        return cleaned

    def security(self, symbol: object) -> Optional[Security]:
        cleaned = valid_symbol(symbol)
        if cleaned is None:
            return None
        if cleaned in self.known:
            return self.known[cleaned]
        if self._missing.get(cleaned, 0) > self.now():
            return None
        self.gateway.call(lambda ib: self._lookup(ib, cleaned))
        return self.known.get(cleaned)

    def _lookup(self, ib: Any, symbol: str) -> Any:
        """Qualified contract or None; negatives are remembered briefly. Runs on the IB thread."""
        if symbol in self._contracts:
            return self._contracts[symbol]
        if self._missing.get(symbol, 0) > self.now():
            return None
        qualified = ib.qualifyContracts(self._mod().Stock(symbol, "SMART", "USD"))
        contract = next((c for c in qualified if c is not None and getattr(c, "conId", 0)), None)
        if contract is None:
            self._missing[symbol] = self.now() + NEGATIVE_TTL
            return None
        self._register(symbol, contract)
        return contract

    def _register(self, symbol: str, contract: Any) -> None:
        names = {s: (name, exchange) for s, name, exchange in DEFAULT_WATCHLIST}
        name, fallback = names.get(symbol, (symbol, "SMART"))
        exchange = getattr(contract, "primaryExchange", "") or fallback
        self._contracts[symbol] = contract
        self.known[symbol] = Security(symbol, name, exchange, "equity", "USD", True, "ibkr")

    def _lookup_many(self, ib: Any, symbols: list[str]) -> None:
        """Qualify several symbols in one request instead of one round trip each. Runs on the IB thread."""
        pending = [s for s in symbols if s not in self._contracts and self._missing.get(s, 0) <= self.now()]
        if len(pending) < 2:
            return
        try:
            qualified = ib.qualifyContracts(*[self._mod().Stock(s, "SMART", "USD") for s in pending])
        except Exception:
            return  # the one-by-one lookup that follows reports the problem
        for contract in qualified:
            if contract is not None and getattr(contract, "conId", 0) and getattr(contract, "symbol", None) in pending:
                self._register(contract.symbol, contract)

    def qualified_contract(self, ib: Any, symbol: str) -> Any:
        """The IB contract for a US stock; call on the IB thread (the broker reuses it)."""
        cleaned = self._normalize(symbol)
        contract = self._lookup(ib, cleaned)
        if contract is None:
            raise ValueError(f"Unknown symbol {cleaned}")
        return contract

    # --- quotes ---

    @staticmethod
    def _snapshot(ticker: Any) -> Optional[tuple[float, Optional[float], Optional[float]]]:
        bid, ask = getattr(ticker, "bid", None), getattr(ticker, "ask", None)
        sane = _usable(bid) and _usable(ask) and bid <= ask
        last = getattr(ticker, "last", None)
        if _usable(last):
            price = float(last)
        elif sane:
            price = (bid + ask) / 2
        elif _usable(getattr(ticker, "close", None)):
            price = float(ticker.close)
        else:
            return None
        return price, (float(bid), float(ask)) if sane else None

    def _subscribe(self, ib: Any, symbol: str) -> Any:
        contract = self._lookup(ib, symbol)
        if contract is None:
            raise ValueError(f"Unknown symbol {symbol}")
        if symbol not in self._tickers:
            self._tickers[symbol] = ib.reqMktData(contract, "", False, False)
        return self._tickers[symbol]

    def _read_on_thread(self, ib: Any, symbol: str, steps: int) -> tuple:
        ticker = self._subscribe(ib, symbol)
        for attempt in range(steps + 1):
            snapshot = self._snapshot(ticker)
            if snapshot is not None:
                return snapshot
            if attempt < steps:
                ib.sleep(0.1)
        raise ValueError(f"No market data for {symbol}. Check your IBKR market data subscriptions.")

    def _archived_last(self, symbol: str) -> list[dict]:
        """The newest stored minute candle: instant, and no request to IBKR."""
        if self.archive is None:
            return []
        span = self.archive.coverage(symbol, "1m")
        return self.archive.bars(symbol, span[1], span[1] + 60, "1m")[-1:] if span else []

    def _last_close(self, symbol: str, max_age: float = 60.0, local_only: bool = False) -> Optional[float]:
        """Close of the newest candle, for when the market is closed or the account has no live-tick subscription."""
        cached = self._closes.get(symbol)
        if cached is not None and self.now() - cached[1] < max_age:
            return cached[0]
        bars = self._archived_last(symbol)
        if not bars and not local_only:
            try:
                bars = self.history(symbol, "1m", 1)
            except Exception:
                bars = []
        if bars:
            self._closes[symbol] = (float(bars[-1]["close"]), self.now())
        return self._closes[symbol][0] if symbol in self._closes else None

    def _read(self, symbol: str, wait: bool = True) -> tuple:
        try:
            return self._read_live(symbol, wait)
        except ValueError:
            if self.last_close_fallback:
                price = self._last_close(self._normalize(symbol), local_only=not wait)  # a non-waiting read never asks IBKR
                if price is not None:
                    return price, None
            raise

    def _read_live(self, symbol: str, wait: bool = True) -> tuple:
        cleaned = self._normalize(symbol)
        ticker = self._tickers.get(cleaned)
        if ticker is not None and self.gateway.connected:
            snapshot = self._snapshot(ticker)
            if snapshot is not None:
                self._no_data.pop(cleaned, None)
                return snapshot
        if self._no_data.get(cleaned, 0) > self.now():
            # The market is closed or the account has no subscription. Say so at once instead of waiting again:
            # the page asks every second, and waiting on the one IB thread would queue everything behind it.
            raise ValueError(f"No market data for {cleaned}. Check your IBKR market data subscriptions.")
        if not wait and ticker is not None:
            # Already subscribed and no tick yet: asking the IB thread again only queues behind its other work.
            raise ValueError(f"No market data for {cleaned} yet.")
        try:
            steps = (5 if self.last_close_fallback else QUOTE_WAIT_STEPS) if wait else 0  # paper falls back to the last candle, so it need not wait
            return self.gateway.call(lambda ib: self._read_on_thread(ib, cleaned, steps))
        except ValueError:
            if wait:  # a non-waiting read learns nothing: it may simply be too early
                self._no_data[cleaned] = self.now() + NO_DATA_TTL
            raise

    def get_live_quote(self, symbol: str, wait: bool = True) -> Quote:
        cleaned = self._normalize(symbol)
        price, spread = self._read(cleaned, wait)
        return Quote(cleaned, Time(int(self.now() * 1_000_000_000)), Money(price),
                     Money(spread[0]) if spread else None, Money(spread[1]) if spread else None, source="ibkr")

    def _live_price(self, symbol: str) -> Optional[float]:
        ticker = self._tickers.get(symbol)
        snapshot = self._snapshot(ticker) if ticker is not None else None
        return snapshot[0] if snapshot else None

    def quotes(self) -> dict[str, dict]:
        """Prices for the watchlist from already-subscribed tickers; never touches the network."""
        result = {}
        for symbol in list(self._symbols):
            ticker = self._tickers.get(symbol)
            snapshot = self._snapshot(ticker) if ticker is not None else None
            if snapshot:
                result[symbol] = {"price": snapshot[0], "bid": snapshot[1][0] if snapshot[1] else None,
                                  "ask": snapshot[1][1] if snapshot[1] else None}
            elif self.last_close_fallback and symbol in self._closes:
                result[symbol] = {"price": self._closes[symbol][0], "bid": None, "ask": None}
        return result

    def price_at(self, symbol: str, minute: int) -> float:
        """Compatibility shim: live price for the present, nearest 1m close for the past."""
        if minute >= self.tick:
            return self._read(symbol)[0]
        count = min(self.tick - minute + 2, self.max_history_minutes)
        bars = self.history(symbol, "1m", count)
        if not bars:
            raise ValueError(f"No price for {symbol} at minute {minute}")
        return min(bars, key=lambda bar: abs(bar["time"] - minute * 60))["close"]

    # --- history ---

    def _fetch(self, ib: Any, symbol: str, interval: str, count: int) -> list[dict]:
        contract = self._lookup(ib, symbol)
        if contract is None:
            raise ValueError(f"Unknown symbol {symbol}")
        step = self.intervals[interval]
        failure = ""
        for attempt_count in (count, max(1, count // 2)):
            try:
                long = interval in LONG
                rows = ib.reqHistoricalData(
                    contract, endDateTime="",
                    durationStr=long_duration(interval, attempt_count) if long else history_duration(attempt_count, step),
                    barSizeSetting=BAR_SIZES[interval], whatToShow="TRADES", useRTH=long,
                    formatDate=2, keepUpToDate=False)
            except ConnectionError:
                raise
            except Exception as exc:
                failure = str(exc)
                continue
            bars = [self._bar(row) for row in rows or []]
            bars = [bar for bar in bars if bar is not None]
            if interval == "1y":
                bars = to_years(bars)
            if bars:
                return bars[-count:]
        raise ValueError(f"No historical data for {symbol} ({interval}). {failure}".strip()
                         + " Check your IBKR market data subscriptions.")

    @staticmethod
    def _bar(row: Any) -> Optional[dict]:
        opened = row.date
        if isinstance(opened, datetime):
            opened = opened.timestamp()
        elif isinstance(opened, date):  # daily and longer bars carry a plain date: open at midnight UTC
            opened = datetime(opened.year, opened.month, opened.day, tzinfo=timezone.utc).timestamp()
        elif isinstance(opened, str) and opened.isdigit() and len(opened) == 8:
            opened = datetime.strptime(opened, "%Y%m%d").replace(tzinfo=timezone.utc).timestamp()
        values = [row.open, row.high, row.low, row.close]
        if not isinstance(opened, (int, float)) or not all(_usable(v) for v in values):
            return None
        volume = row.volume if isinstance(row.volume, (int, float)) and row.volume > 0 else 0
        return {"time": int(opened), "open": float(row.open), "high": float(row.high), "low": float(row.low),
                "close": float(row.close), "volume": int(volume)}

    def _bars(self, symbol: str, interval: str, count: int, ttl: float = HISTORY_TTL) -> list[dict]:
        key = (symbol, interval, count)
        with self._lock:
            cached = self._history.get(key)
        if cached is not None and self.now() - cached[0] < ttl:
            return cached[1]
        bars = self.gateway.call(lambda ib: self._fetch(ib, symbol, interval, count), timeout=30)
        self._save(symbol, interval, bars)
        with self._lock:
            self._history[key] = (self.now(), bars)
        return bars

    def _save(self, symbol: str, interval: str, bars: list[dict]) -> None:
        """Keep every finished candle that was fetched, and remember which stretch is now fully known."""
        if self.archive is None or interval not in SAVED or not bars:
            return
        step = self.intervals[interval] * 60
        done = [bar for bar in bars if bar["time"] + step <= self.clock]
        if done:
            self.archive.store(symbol, done, interval)
            self.archive.mark(symbol, interval, done[0]["time"], done[-1]["time"] + step)

    def _stored(self, symbol: str, interval: str, count: int) -> list[dict]:
        """The last ``count`` candles of a saved size. Candles fetched before are read from the archive; IBKR is asked
        only for what is newer than the newest saved candle (and for the candle still forming)."""
        step = self.intervals[interval] * 60
        now = int(self.clock)
        key = (symbol, interval)
        have = self.archive.count(symbol, interval)
        tail: list[dict] = []
        try:
            if have < count - 1 and not self._short.get(key):
                tail = self._bars(symbol, interval, count, ttl=120)
                if len(tail) < count:
                    self._short[key] = True  # the market has no older candles than these
            else:
                cover = self.archive.coverage(symbol, interval)
                behind = -(-(now - cover[1]) // step) if cover else count
                tail = self._bars(symbol, interval, max(3, min(behind + 2, count)), ttl=120)
        except (ConnectionError, ValueError):
            if not have:
                raise  # nothing saved to fall back on
        rows = self.archive.bars(symbol, 0, now - step + 1, interval)[-count:]
        return rows + [bar for bar in tail if bar["time"] + step > now]

    def _daily(self, symbol: str, count: int) -> list[dict]:
        """The last ``count`` daily candles. Finished days are kept in the archive for good; IBKR is asked only for
        days that are not stored yet and for the day still forming."""
        day = 86400
        finished = int(self.clock) // day * day  # candles opening before this are final
        stored = self.archive.count(symbol, "1d")
        tail: list[dict] = []
        try:
            if stored < count - 1 and not self._daily_full.get(symbol):
                tail = self._bars(symbol, "1d", count, ttl=120)
                if len(tail) < count:
                    self._daily_full[symbol] = True  # the market has no older candles than these
            else:
                cover = self.archive.coverage(symbol, "1d")
                missing = (finished - cover[1]) // day if cover else count
                tail = self._bars(symbol, "1d", max(3, min(missing + 3, count)), ttl=120)
            self.archive.store(symbol, [bar for bar in tail if bar["time"] < finished], "1d")
        except (ConnectionError, ValueError):
            if not stored:
                raise  # nothing saved to fall back on
        rows = self.archive.bars(symbol, 0, finished, "1d")[-count:]
        return rows + [bar for bar in tail if bar["time"] >= finished]

    def _weekly(self, symbol: str, count: int) -> list[dict]:
        """Weekly candles built from the stored daily ones; weeks start on Monday."""
        days = self._daily(symbol, min(count * 5 + 10, LONG_CAP))
        return aggregate(days, 7 * 1440, origin=4 * 86400)[-count:]

    def _patched(self, bars: list[dict], symbol: str, interval: str) -> list[dict]:
        """Copies of the bars with the still-forming last one carrying the latest live price."""
        result = [dict(bar) for bar in bars]
        price = self._live_price(symbol)
        if result and price is not None and result[-1]["time"] + self.intervals[interval] * 60 > self.now():
            last = result[-1]
            last["close"], last["high"], last["low"] = price, max(last["high"], price), min(last["low"], price)
        return result

    def history(self, symbol: str, interval: str, count: int, end_tick: int | None = None) -> list[dict]:
        """Oldest-first candles; ``end_tick`` only trims later bars, since IBKR serves up to now."""
        if interval not in self.intervals:
            raise ValueError(f"Unsupported interval {interval!r}")
        cleaned = self._normalize(symbol)
        cap = LONG_CAP if interval in LONG else self.max_history_minutes // self.intervals[interval]
        count = max(1, min(int(count), cap))
        if self.archive is not None and interval == "1d":
            raw = self._daily(cleaned, count)
        elif self.archive is not None and interval == "1w":
            raw = self._weekly(cleaned, count)
        elif self.archive is not None and interval in SAVED:
            raw = self._stored(cleaned, interval, count)
        else:
            raw = self._bars(cleaned, interval, count)
        bars = self._patched(raw, cleaned, interval)
        if end_tick is not None and end_tick < self.tick:
            bars = [bar for bar in bars if bar["time"] <= end_tick * 60] or bars[:1]
        return bars

    @staticmethod
    def chart_bars(interval: str) -> int:
        """How many candles the chart wants by default for this size."""
        return CHART_BARS[interval]

    def chart(self, symbol: str, interval: str, end_tick: int | None = None, count: int | None = None) -> list[dict]:
        return self.history(symbol, interval, min(count or CHART_BARS[interval], CHART_BARS[interval]), end_tick)

    @property
    def completed_tick(self) -> int:
        return self.tick  # ``tick`` is already the last finished minute

    def closed_history(self, symbol: str, interval: str, count: int) -> list[dict]:
        """Only finished candles, which is what a strategy should be shown."""
        step_seconds = self.intervals[interval] * 60
        return [b for b in self.history(symbol, interval, count) if b["time"] + step_seconds <= self.clock]

    def history_range(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[dict]:
        """Finished candles with open time in [start_ts, end_ts), fetched in chunks small enough for IBKR."""
        if interval not in self.intervals:
            raise ValueError(f"Unsupported interval {interval!r}")
        if interval in LONG:
            raise ValueError("Date ranges are available for candle sizes up to 4 hours")
        cleaned = self._normalize(symbol)
        if self.archive is not None:
            return self._archived_range(cleaned, interval, int(start_ts), int(end_ts))
        step_seconds = self.intervals[interval] * 60
        found = self._fetch_chunks(cleaned, interval, int(start_ts), min(int(end_ts), self.clock))
        bars = [bar for _, bar in sorted(found.items()) if start_ts <= bar["time"] < end_ts and bar["time"] + step_seconds <= self.clock]
        if not bars:
            raise ValueError(f"No historical data for {cleaned} ({interval}) in that period. Check your IBKR market data subscriptions.")
        return bars

    def _fetch_chunks(self, symbol: str, interval: str, start_ts: int, cursor: int) -> dict[int, dict]:
        """Candles for [start_ts, cursor) by time, newest chunk first, pausing between requests."""
        found: dict[int, dict] = {}
        chunk = RANGE_CHUNK_DAYS[interval] * 86_400
        while cursor > start_ts:
            begin = max(int(start_ts), cursor - chunk)
            rows = self.gateway.call(lambda ib, a=begin, b=cursor: self._fetch_range(ib, symbol, interval, a, b), timeout=60)
            found.update({bar["time"]: bar for bar in rows})
            cursor = begin
            if cursor > start_ts:
                self.pause(RANGE_PAUSE)  # IBKR throttles bursts of history requests
        return found

    def _native_range(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[dict]:
        """Candles of a saved size straight from IBKR's own bars of that size (one request covers weeks), kept in the
        archive. Only stretches never fetched before are requested."""
        step = self.intervals[interval] * 60
        start, end = start_ts - start_ts % step, min(end_ts, int(self.clock) - int(self.clock) % step)
        if end > start:
            for begin, finish in self.archive.missing(symbol, interval, start, end):
                found = self._fetch_chunks(symbol, interval, begin, finish)
                rows = [bar for _, bar in sorted(found.items()) if begin <= bar["time"] < finish and bar["time"] + step <= self.clock]
                self.archive.store(symbol, rows, interval)
                self.archive.mark(symbol, interval, begin, finish)  # also when it held no candles: that stretch is now known
        return [bar for bar in self.archive.bars(symbol, start_ts, end_ts, interval)]

    def _minutes_missing(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> bool:
        """True when the saved 1-minute candles do not already cover the range."""
        step = self.intervals[interval]
        start, end = start_ts - start_ts % (step * 60), min(end_ts, self.clock)
        cover, probed = self.archive.coverage(symbol), self._probed.get(symbol)
        if end <= start:
            return False
        if cover is None:
            return True
        before = start < cover[0] and not (probed and start >= probed[0])
        after = end > cover[1] + 60 and not (probed and end - probed[1] <= 60)
        return before or after

    def _archived_range(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[dict]:
        """Serve from the archive, asking IBKR only for the part before its first and after its last candle."""
        if interval in SAVED and self._minutes_missing(symbol, interval, start_ts, end_ts):
            # The saved 1-minute candles do not cover this range, so build nothing from them: ask IBKR for candles of this
            # size, which takes a handful of requests instead of hundreds.
            try:
                native = self._native_range(symbol, interval, start_ts, end_ts)
            except ValueError:
                native = []
            if native:
                return native
        step = self.intervals[interval]
        start = start_ts - start_ts % (step * 60)  # whole candles, so the first one is not short of minutes
        end = min(end_ts, self.clock)
        cover = self.archive.coverage(symbol)
        probed = self._probed.get(symbol)
        gaps = []
        if end > start:
            if cover is None:
                gaps.append((start, end))
            else:
                if start < cover[0] and not (probed and start >= probed[0]):
                    gaps.append((start, cover[0]))
                if end > cover[1] + 60 and not (probed and end - probed[1] <= 60):
                    gaps.append((cover[1] + 60, end))
        for begin, finish in gaps:
            found = self._fetch_chunks(symbol, "1m", begin, finish)
            rows = [bar for _, bar in sorted(found.items()) if begin <= bar["time"] < finish and bar["time"] + 60 <= self.clock]
            self.archive.store(symbol, rows)
            low, high = self._probed.setdefault(symbol, [begin, finish])
            self._probed[symbol] = [min(low, begin), max(high, finish)]
        bars = aggregate(self.archive.bars(symbol, start, end_ts), step, until=self.clock)
        bars = [bar for bar in bars if start_ts <= bar["time"] < end_ts]
        if not bars:
            raise ValueError(f"No historical data for {symbol} ({interval}) in that period. Check your IBKR market data subscriptions.")
        return bars

    # --- archive source (used by the history backfiller) ---

    @staticmethod
    def _epoch(value: Any) -> Optional[int]:
        """Epoch seconds from the datetime, number or digit string IBKR may answer with; None for anything else."""
        if isinstance(value, datetime):
            return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp())
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
        return None

    def head_timestamp(self, symbol: str) -> Optional[int]:
        """Earliest time IBKR has trade data for the symbol, or None when it does not say."""
        cleaned = self._normalize(symbol)

        def run(ib: Any) -> Any:
            contract = self._lookup(ib, cleaned)
            if contract is None:
                raise ValueError(f"Unknown symbol {cleaned}")
            return ib.reqHeadTimeStamp(contract, whatToShow="TRADES", useRTH=False, formatDate=2)
        value = self.gateway.call(run, timeout=30)
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        return self._epoch(value)

    def fetch_minutes(self, symbol: str, begin_ts: int, end_ts: int) -> list[dict]:
        """1-minute candles with open time in [begin_ts, end_ts); one IBKR request."""
        cleaned = self._normalize(symbol)
        begin, end = int(begin_ts), int(end_ts)
        if end <= begin:
            return []
        rows = self.gateway.call(lambda ib: self._fetch_range(ib, cleaned, "1m", begin, end), timeout=60)
        return sorted((bar for bar in rows if begin <= bar["time"] < end), key=lambda bar: bar["time"])

    def _fetch_range(self, ib: Any, symbol: str, interval: str, begin: int, end: int) -> list[dict]:
        contract = self._lookup(ib, symbol)
        if contract is None:
            raise ValueError(f"Unknown symbol {symbol}")
        rows = ib.reqHistoricalData(
            contract, endDateTime=datetime.fromtimestamp(end, tz=timezone.utc), durationStr=f"{max(1, math.ceil((end - begin) / 86_400))} D",
            barSizeSetting=BAR_SIZES[interval], whatToShow="TRADES", useRTH=False, formatDate=2, keepUpToDate=False)
        return [bar for bar in (self._bar(row) for row in rows or []) if bar is not None]

    def bar_now(self, symbol: str, interval: str) -> Optional[dict]:
        """The candle still forming for this interval, or None when the latest bar already closed."""
        bars = self.history(symbol, interval, 2)
        last = bars[-1] if bars else None
        if last is None or last["time"] + self.intervals[interval] * 60 <= self.now():
            return None
        return last

    # --- watchlist ---

    def _saved_watchlist(self) -> tuple[list[str], int]:
        doc = self.store.get_document("watchlist", "watchlist")
        return (list(doc.get("symbols", [])), doc["version"]) if doc else ([], 0)

    @staticmethod
    def _merge_watchlist(saved: list[str]) -> list[str]:
        defaults = [symbol for symbol, _, _ in DEFAULT_WATCHLIST]
        extras = []
        for symbol in saved:
            cleaned = valid_symbol(symbol)
            if cleaned and cleaned not in defaults and cleaned not in extras:
                extras.append(cleaned)
        return (defaults + extras)[:WATCHLIST_LIMIT]

    def _remember(self, symbol: str) -> None:
        for _ in range(5):
            saved, version = self._saved_watchlist()
            merged = self._merge_watchlist(saved + [symbol])
            doc = {"_id": "watchlist", "version": version + 1, "symbols": merged}
            if self.store.compare_and_swap("watchlist", doc, version):
                self._symbols = merged
                return

    def _prime(self, symbols: list[str]) -> None:
        """Subscribe every watchlist symbol in one pass and wait once, not once per symbol."""
        def run(ib: Any) -> None:
            fresh = []  # only symbols subscribed just now are worth waiting for
            self._lookup_many(ib, symbols)
            for symbol in symbols:
                if self._no_data.get(symbol, 0) > self.now():
                    continue
                existed = symbol in self._tickers
                try:
                    ticker = self._subscribe(ib, symbol)
                except (ValueError, KeyError):
                    continue
                if not existed:
                    fresh.append(ticker)
            for _ in range(10 if self.last_close_fallback else QUOTE_WAIT_STEPS):
                if all(self._snapshot(t) is not None for t in fresh):
                    return
                ib.sleep(0.1)
        self.gateway.call(run, timeout=60)
        if self.last_close_fallback:
            for symbol in symbols:
                if self._live_price(symbol) is None:
                    self._last_close(symbol, max_age=300.0, local_only=True)

    def _reference_bars(self, symbol: str, fetch: bool = True) -> Optional[list[float]]:
        """Closes of the last 31 five-minute bars, cached long; None (briefly cached) when unavailable.
        With ``fetch`` off, only what is already cached is returned, so a page load never waits on a request per symbol."""
        cached = self._reference.get(symbol)
        if cached is not None and self.now() - cached[0] < (REFERENCE_TTL if cached[1] else NEGATIVE_TTL):
            return cached[1]
        if not fetch:
            return None
        try:
            closes = [bar["close"] for bar in self._patched(self._bars(symbol, "5m", 31, REFERENCE_TTL), symbol, "5m")]
        except Exception:
            closes = None
        if closes is not None and len(closes) < 13:
            closes = None
        self._reference[symbol] = (self.now(), closes)
        return closes

    def _instrument(self, symbol: str, wait: bool, fetch: bool = True) -> dict:
        security = self.security(symbol)
        if security is None:
            raise ValueError(f"Unknown symbol {symbol}")
        price, spread = self._read(security.symbol, wait)
        closes = self._reference_bars(security.symbol, fetch)
        if closes:
            reference = closes[-13]
            change, percent, spark = round(price - reference, 2), 100 * (price / reference - 1), closes[::2]
        else:
            change, percent, spark = 0.0, 0.0, [price, price]
        return {"symbol": security.symbol, "name": security.name, "exchange": security.exchange,
                "currency": security.currency, "price": price, "bid": spread[0] if spread else price,
                "ask": spread[1] if spread else price, "change": change, "percent": percent, "spark": spark}

    def instrument_quote(self, symbol: str) -> dict:
        return self._instrument(symbol, True)

    def watchlist(self, extra: str | None = None) -> list[dict]:
        """Watchlist rows shaped like TerminalSimulation; symbols without data are skipped, never fatal."""
        symbols = list(self._symbols)
        candidate = valid_symbol(extra) if extra else None
        if candidate and candidate not in symbols:
            try:
                if self.security(candidate) is not None:
                    if len(symbols) < WATCHLIST_LIMIT:
                        self._remember(candidate)
                        symbols = list(self._symbols)
                    if candidate not in symbols:
                        symbols.append(candidate)
            except Exception:
                pass
        try:
            self._prime(symbols)
        except Exception:
            pass
        rows = []
        for symbol in symbols:
            try:
                rows.append(self._instrument(symbol, False, fetch=False))
            except Exception:
                continue
        self._warm_references(symbols)
        return rows

    def _warm_references(self, symbols: list[str]) -> None:
        """Fetch the change-and-sparkline data in the background, one symbol at a time, so the watchlist shows at once."""
        missing = [s for s in symbols if self._reference_bars(s, fetch=False) is None or (self.last_close_fallback and s not in self._closes and self._live_price(s) is None)]
        if not missing or (self._warming is not None and self._warming.is_alive()):
            return

        def run() -> None:
            for symbol in missing:
                try:
                    if self.last_close_fallback:
                        self._last_close(symbol, max_age=300.0)
                    self._reference_bars(symbol)
                    if self.archive is not None:
                        self._daily(symbol, CHART_BARS["1d"])  # keep the daily history on disk for charts and backtests
                except Exception:
                    pass
        self._warming = threading.Thread(target=run, name="watchlist-warmup", daemon=True)
        self._warming.start()

    # --- search ---

    def find(self, query: str) -> list[Security]:
        """Known and default matches first, then IBKR symbol search (US stocks only, max 20)."""
        text = (query or "").strip()
        needle = text.upper()
        found: dict[str, Security] = {}
        local = dict(self.known)
        for symbol, name, exchange in DEFAULT_WATCHLIST:
            local.setdefault(symbol, Security(symbol, name, exchange, "equity", "USD", True, "ibkr"))
        for symbol, security in local.items():
            if not needle or needle in symbol or text.lower() in security.name.lower():
                found[symbol] = security
        if text:
            try:
                matches = self.gateway.call(lambda ib: list(ib.reqMatchingSymbols(text) or []))
            except Exception:
                matches = []
            for match in matches:
                contract = match.contract
                symbol = valid_symbol(getattr(contract, "symbol", None))
                if symbol and symbol not in found and getattr(contract, "secType", "") == "STK" \
                        and getattr(contract, "currency", "") == "USD":
                    found[symbol] = Security(symbol, symbol, getattr(contract, "primaryExchange", "") or "SMART",
                                             "equity", "USD", True, "ibkr")
        ordered = sorted(found.values(), key=lambda s: s.symbol != needle)
        return ordered[:20]
