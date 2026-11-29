from __future__ import annotations

from typing import List, Optional

from backend.app.domain.market_bar import MarketBar
from backend.app.domain.quote import Quote
from backend.app.domain.security import Security
from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe
from backend.app.interface_adapters.market_data_providers.market_data_provider_adapter import (
    MarketDataProviderAdapter,
)
from backend.app.use_cases.get_historical_data.get_historical_data_data_access_interface import (
    GetHistoricalDataDataAccessInterface,
)
from backend.app.use_cases.get_live_quote.get_live_quote_data_access_interface import (
    GetLiveQuoteDataAccessInterface,
)
from backend.app.use_cases.search_securities.search_securities_data_access_interface import (
    SearchSecuritiesDataAccessInterface,
)

from .document_store_interface import DocumentStoreInterface


class MarketDataAccess(
    GetHistoricalDataDataAccessInterface,
    GetLiveQuoteDataAccessInterface,
    SearchSecuritiesDataAccessInterface,
):
    """
    Unified Clean Architecture Data Access object that composes:
      1. Any NoSQL DocumentStoreInterface (JSON file, In-Memory, or MongoDB)
      2. Any MarketDataProviderAdapter (Mock, CSV, Alpaca, IBKR, Massive)

    Swapping either the database or the data vendor requires zero changes
    to domain entities, interactors, or strategy files.
    """

    BARS_COLLECTION = "ohlcv_bars"
    TICKS_COLLECTION = "live_ticks"
    INSTRUMENTS_COLLECTION = "instruments"

    def __init__(
        self,
        store: DocumentStoreInterface,
        provider: MarketDataProviderAdapter,
    ) -> None:
        self._store = store
        self._provider = provider

    # -------- GetHistoricalDataDataAccessInterface --------
    def get_stored_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        sym = symbol.upper()
        tf = timeframe.value

        def _matches(doc: dict) -> bool:
            meta = doc.get("meta", {})
            if meta.get("symbol") != sym or meta.get("timeframe") != tf:
                return False
            ts_ns = doc.get("ts_ns")
            if start_time is not None and ts_ns < start_time.get():
                return False
            if end_time is not None and ts_ns > end_time.get():
                return False
            return True

        docs = self._store.find(
            self.BARS_COLLECTION,
            predicate=_matches,
            sort_key=lambda d: d["ts_ns"],
            reverse=False,
            limit=limit,
        )
        return [MarketBar.from_document(d) for d in docs]

    def save_bars(self, bars: List[MarketBar]) -> int:
        docs = [b.to_document() for b in bars]
        return self._store.insert_many(
            self.BARS_COLLECTION,
            docs,
            dedupe_key=lambda d: (d["meta"]["symbol"], d["meta"]["timeframe"], d["ts_ns"]),
        )

    def fetch_bars_from_provider(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        return self._provider.get_historical_bars(
            symbol=symbol,
            timeframe=timeframe,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
        )

    # -------- GetLiveQuoteDataAccessInterface --------
    def fetch_live_quote(self, symbol: str) -> Optional[Quote]:
        return self._provider.get_live_quote(symbol)

    def save_quote(self, quote: Quote) -> None:
        self._store.insert_one(self.TICKS_COLLECTION, quote.to_document())

    def get_latest_stored_quote(self, symbol: str) -> Optional[Quote]:
        sym = symbol.upper()
        doc = self._store.find_latest(
            self.TICKS_COLLECTION,
            predicate=lambda d: d.get("meta", {}).get("symbol") == sym,
            sort_key=lambda d: d["ts_ns"],
        )
        return Quote.from_document(doc) if doc is not None else None

    # -------- SearchSecuritiesDataAccessInterface --------
    def search_stored_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        q = query.strip().lower()

        def _matches(doc: dict) -> bool:
            if asset_class and doc.get("asset_class", "").lower() != asset_class.lower():
                return False
            return q in doc.get("symbol", "").lower() or q in doc.get("name", "").lower()

        docs = self._store.find(
            self.INSTRUMENTS_COLLECTION,
            predicate=_matches,
            sort_key=lambda d: d.get("symbol", ""),
            limit=limit,
        )
        return [Security.from_document(d) for d in docs]

    def save_securities(self, securities: List[Security]) -> int:
        docs = [s.to_document() for s in securities]
        return self._store.upsert_many(self.INSTRUMENTS_COLLECTION, docs, key_field="_id")

    def search_provider_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        return self._provider.search_securities(query=query, asset_class=asset_class, limit=limit)
