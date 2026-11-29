"""Where historical candles are kept for good, so charts and backtests read them locally instead of asking the
market again. The live market archives 1-minute candles and aggregates every other size from them; daily candles
("1d") are also accepted, for markets whose data is generated once."""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable

Bar = dict  # {"time": open time in epoch seconds, "open", "high", "low", "close", "volume"}
INTERVALS = ("1m", "5m", "15m", "30m", "1h", "4h", "1d")


@runtime_checkable
class BarArchiveInterface(Protocol):
    def store(self, symbol: str, bars: list[Bar], interval: str = "1m") -> int:
        """Idempotent upsert of candles; returns the number of rows written."""

    def bars(self, symbol: str, start_ts: int, end_ts: int, interval: str = "1m") -> list[Bar]:
        """Candles with open time in [start_ts, end_ts), oldest first."""

    def coverage(self, symbol: str, interval: str = "1m") -> Optional[tuple[int, int]]:
        """First and last stored open times, or None when nothing is stored."""

    def count(self, symbol: str, interval: str = "1m") -> int: ...

    def mark(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> None:
        """Record that [start_ts, end_ts) was fully fetched, so an empty stretch is known to be empty, not unknown."""

    def missing(self, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[tuple[int, int]]:
        """The parts of [start_ts, end_ts) that were never fetched, oldest first."""

    def symbols(self, interval: str = "1m") -> list[str]: ...
