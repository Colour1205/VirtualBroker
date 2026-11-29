"""What the application needs from a market. The simulation, the Interactive Brokers feed and any future vendor
implement these, so nothing above this layer knows which one is running.

The interface is split so a feed only promises what it can do (interface segregation): every feed gives quotes and
candles; only a feed that can push updates is a ``StreamingMarketFeedInterface``; only one that can answer a date
range is a ``RangeHistoryInterface``.
"""
from __future__ import annotations

from typing import Mapping, Optional, Protocol, runtime_checkable

from backend.app.domain.quote import Quote
from backend.app.domain.security import Security

Candle = dict  # {"time": open time in epoch seconds, "open", "high", "low", "close", "volume"}


@runtime_checkable
class MarketFeedInterface(Protocol):
    securities: Mapping[str, Security]
    intervals: Mapping[str, int]  # candle name -> minutes, for example {"5m": 5}
    realtime: bool  # True when the market moves on its own, False when it is stepped by hand
    start_time: int

    @property
    def clock(self) -> int:
        """Current market time in epoch seconds."""

    @property
    def tick(self) -> int:
        """Index of the minute in progress."""

    @property
    def completed_tick(self) -> int:
        """Index of the newest minute whose candle has finished."""

    def get_live_quote(self, symbol: str) -> Optional[Quote]: ...

    def price_at(self, symbol: str, minute: int) -> float: ...

    def history(self, symbol: str, interval: str, count: int, end_tick: Optional[int] = None) -> list[Candle]:
        """The newest ``count`` candles. The last one may still be forming."""

    def closed_history(self, symbol: str, interval: str, count: int) -> list[Candle]:
        """Only finished candles. This is what strategies and backtests are allowed to see."""

    def chart(self, symbol: str, interval: str, end_tick: Optional[int] = None, count: int = 300) -> list[Candle]: ...

    def watchlist(self, extra: Optional[str] = None) -> list[dict]: ...

    def instrument_quote(self, symbol: str) -> dict: ...

    def find(self, query: str) -> list[Security]: ...


@runtime_checkable
class StreamingMarketFeedInterface(MarketFeedInterface, Protocol):
    def bar_now(self, symbol: str, interval: str) -> Optional[Candle]:
        """The candle in progress, grouped by the feed from its own ticks."""

    def quotes(self) -> dict[str, dict]:
        """{symbol: {"price", "bid", "ask"}} for the watchlist, without waiting on the network."""


@runtime_checkable
class RangeHistoryInterface(Protocol):
    def history_range(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[Candle]:
        """Finished candles whose open time is in [start_ts, end_ts)."""
