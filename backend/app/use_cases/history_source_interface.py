"""What the backfiller needs from a market that can serve old 1-minute candles."""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class HistorySourceInterface(Protocol):
    def head_timestamp(self, symbol: str) -> Optional[int]:
        """Earliest time (epoch seconds) the market has data for the symbol, or None when unknown."""

    def fetch_minutes(self, symbol: str, begin_ts: int, end_ts: int) -> list[dict]:
        """1-minute candles with open time in [begin_ts, end_ts); [] for closed periods.

        Raises ValueError when the request is refused and ConnectionError when the market cannot be reached."""
