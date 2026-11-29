from __future__ import annotations

from typing import List, Optional

from backend.app.domain.market_bar import MarketBar
from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe


class GetHistoricalDataDataAccessInterface:
    """Port abstracting both NoSQL persistence and swappable market-data feeds."""

    def get_stored_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        raise NotImplementedError

    def save_bars(self, bars: List[MarketBar]) -> int:
        raise NotImplementedError

    def fetch_bars_from_provider(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        raise NotImplementedError
