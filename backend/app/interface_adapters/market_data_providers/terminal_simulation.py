"""Repeatable, minute-by-minute paper prices used by the browser terminal."""
from dataclasses import replace
from decimal import Decimal
from functools import lru_cache
from random import Random

from backend.app.domain.security import Security
from backend.app.domain.value_objects.time import Time
from .mock_market_data_adapter import MockMarketDataAdapter


class TerminalSimulation(MockMarketDataAdapter):
    start_time = 1795791600  # UTC clock for the synthetic session
    intervals = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60}
    max_history_minutes = 24_000  # keeps one request to a couple of seconds on a cold cache
    realtime = False

    def __init__(self, tick: int):
        super().__init__()
        self.tick = tick
        # Offline starting prices, in simulated USD.
        for symbol, name, exchange, base in [
            ("AMD", "Advanced Micro Devices", "NASDAQ", 165), ("AMZN", "Amazon", "NASDAQ", 210),
            ("GOOGL", "Alphabet Class A", "NASDAQ", 190), ("META", "Meta Platforms", "NASDAQ", 560),
            ("TSLA", "Tesla", "NASDAQ", 295), ("JPM", "JPMorgan Chase", "NYSE", 240),
            ("DIS", "Walt Disney", "NYSE", 110), ("SPY", "SPDR S&P 500 ETF Trust", "NYSE Arca", 580),
        ]:
            self._catalog.append(Security(symbol, name, exchange, "etf" if symbol == "SPY" else "equity",
                                          "USD", True, self.provider_name))
            self._base_prices[symbol] = self._quote_prices[symbol] = Decimal(base)
        self.securities = {s.symbol: s for s in self.search_securities("") if s.currency == "USD"}
        self.bases = {s: self.get_live_quote(s).last.amount() for s in self.securities}
        self.seek(tick)

    @staticmethod
    @lru_cache(maxsize=4096)
    def _noise(symbol: str, index: int, scale: int) -> float:
        return Random(f"{symbol}:{scale}:{index}").uniform(-1, 1)

    @lru_cache(maxsize=131072)
    def price_at(self, symbol: str, minute: int) -> float:
        drift = 0.0
        for scale, amplitude in ((140, .019), (35, .012), (9, .004), (3, .002), (1, .0014)):
            index, offset = divmod(minute, scale)
            weight = offset / scale
            left = self._noise(symbol, index, scale)
            right = self._noise(symbol, index + 1, scale)
            drift += amplitude * (left + weight * (right - left))
        return round(self.bases[symbol] * (1 + drift), 2)

    def seek(self, tick: int) -> None:
        self.tick = tick
        for symbol in self.securities:
            self.set_price(symbol, self.price_at(symbol, tick))

    @property
    def clock(self):
        return self.start_time + 60 * self.tick

    def get_live_quote(self, symbol):
        quote = super().get_live_quote(symbol)
        return replace(quote, timestamp=Time(self.clock * 1_000_000_000)) if quote else None

    @lru_cache(maxsize=65536)
    def minute_bar(self, symbol: str, minute: int) -> dict:
        opening, close = self.price_at(symbol, minute - 1), self.price_at(symbol, minute)
        rng = Random(f"bar:{symbol}:{minute}")
        spread = self.bases[symbol] * .0009
        return {"time": self.start_time + 60 * minute, "open": opening, "close": close,
                "high": round(max(opening, close) + rng.random() * spread, 2),
                "low": round(min(opening, close) - rng.random() * spread, 2),
                "volume": rng.randint(1600, 30000)}

    def history(self, symbol: str, interval: str, count: int, end_tick: int | None = None) -> list[dict]:
        """The last ``count`` candles ending at ``end_tick``; earlier minutes extend before the session start."""
        step = self.intervals[interval]
        count = max(1, min(count, self.max_history_minutes // step))
        end_tick = self.tick if end_tick is None else min(end_tick, self.tick)
        bucket = end_tick - end_tick % step
        result = []
        for first in range(bucket - (count - 1) * step, bucket + 1, step):
            rows = [self.minute_bar(symbol, i) for i in range(first, min(first + step, end_tick + 1))]
            result.append({"time": rows[0]["time"], "open": rows[0]["open"], "close": rows[-1]["close"],
                           "high": max(b["high"] for b in rows), "low": min(b["low"] for b in rows),
                           "volume": sum(b["volume"] for b in rows)})
        return result

    def history_range(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[dict]:
        """Finished candles whose label time is in [start_ts, end_ts)."""
        step = self.intervals[interval]
        first = -(-(start_ts - self.start_time) // (60 * step)) * step  # round up to the candle grid
        out = []
        for minute in range(first, self.tick + 1, step):
            if self.start_time + 60 * minute >= end_ts or minute + step - 1 > self.tick:
                break
            rows = [self.minute_bar(symbol, i) for i in range(minute, minute + step)]
            out.append({"time": rows[0]["time"], "open": rows[0]["open"], "close": rows[-1]["close"],
                        "high": max(b["high"] for b in rows), "low": min(b["low"] for b in rows),
                        "volume": sum(b["volume"] for b in rows)})
        return out

    def chart(self, symbol: str, interval: str, end_tick: int | None = None, count: int = 300) -> list[dict]:
        return self.history(symbol, interval, count, end_tick)

    def instrument_quote(self, symbol: str) -> dict:
        security = self.securities[symbol]
        quote = self.get_live_quote(symbol)
        prices = [self.price_at(symbol, i) for i in range(self.tick - 60, self.tick + 1)]
        return {"symbol": symbol, "name": security.name, "exchange": security.exchange,
                "currency": security.currency, "price": prices[-1], "bid": quote.bid.amount(),
                "ask": quote.ask.amount(), "change": round(prices[-1] - prices[0], 2),
                "percent": 100 * (prices[-1] / prices[0] - 1), "spark": prices[::2]}

    @property
    def completed_tick(self) -> int:
        """The newest minute whose candle has finished. In stepped mode a tick closes its own candle."""
        return self.tick

    def closed_history(self, symbol: str, interval: str, count: int) -> list[dict]:
        return self.history(symbol, interval, count)

    def find(self, query: str) -> list:
        """Instruments whose ticker or name contains the text, exact ticker first."""
        text = query.strip().lower()
        matches = [s for s in self.securities.values() if text in s.symbol.lower() or text in s.name.lower()]
        matches.sort(key=lambda s: (s.symbol.lower() != text, not s.symbol.lower().startswith(text), s.symbol))
        return matches

    def watchlist(self, extra: str | None = None) -> list[dict]:
        first = [s for s in ("NVDA", "AAPL", "MSFT", "BTCUSD") if s in self.securities]
        rest = sorted(s for s in self.securities if s not in first)
        return [self.instrument_quote(symbol) for symbol in first + rest]
