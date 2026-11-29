from __future__ import annotations

from typing import List, Optional

from backend.app.domain.market_bar import MarketBar
from backend.app.domain.quote import Quote
from backend.app.domain.security import Security
from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe


class MarketDataProviderAdapter:
    """
    Swappable external market-data adapter interface.
    Implement this class to plug in any broker or vendor (IBKR, Alpaca, Massive, CSV, Mock)
    without modifying any use case or strategy file.
    """

    @property
    def provider_name(self) -> str:
        raise NotImplementedError

    def get_historical_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        raise NotImplementedError

    def get_live_quote(self, symbol: str) -> Optional[Quote]:
        raise NotImplementedError

    def search_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        raise NotImplementedError
