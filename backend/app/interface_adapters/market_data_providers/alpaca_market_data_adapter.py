from __future__ import annotations

import os
from typing import List, Optional

from backend.app.domain.Exceptions import MarketDataUnavailableError
from backend.app.domain.market_bar import MarketBar
from backend.app.domain.quote import Quote
from backend.app.domain.security import Security
from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe

from .market_data_provider_adapter import MarketDataProviderAdapter


class AlpacaMarketDataAdapter(MarketDataProviderAdapter):
    """
    Ready-to-wire Alpaca Market Data adapter.
    Reads ALPACA_API_KEY and ALPACA_SECRET_KEY from environment variables (never hardcoded).
    Swap this into app_factory.py once `alpaca-py` is installed in your local virtualenv.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        secret_key: Optional[str] = None,
    ) -> None:
        self._api_key = api_key or os.getenv("ALPACA_API_KEY")
        self._secret_key = secret_key or os.getenv("ALPACA_SECRET_KEY")
        if not self._api_key or not self._secret_key:
            raise MarketDataUnavailableError(
                "Missing ALPACA_API_KEY or ALPACA_SECRET_KEY environment variables."
            )

    @property
    def provider_name(self) -> str:
        return "alpaca"

    def get_historical_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        raise MarketDataUnavailableError(
            "Install `alpaca-py` and wire StockHistoricalDataClient.get_stock_bars here."
        )

    def get_live_quote(self, symbol: str) -> Optional[Quote]:
        raise MarketDataUnavailableError(
            "Install `alpaca-py` and wire StockHistoricalDataClient.get_stock_latest_quote here."
        )

    def search_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        raise MarketDataUnavailableError(
            "Install `alpaca-py` and wire TradingClient.get_all_assets here."
        )
