from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional

from backend.app.domain.market_bar import MarketBar
from backend.app.domain.quote import Quote
from backend.app.domain.security import Security
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe

from .market_data_provider_adapter import MarketDataProviderAdapter


_TIMEFRAME_SECONDS: Dict[Timeframe, int] = {
    Timeframe.M1: 60,
    Timeframe.M5: 300,
    Timeframe.M15: 900,
    Timeframe.M30: 1800,
    Timeframe.H1: 3600,
    Timeframe.H4: 14400,
    Timeframe.D1: 86400,
}


class MockMarketDataAdapter(MarketDataProviderAdapter):
    """Deterministic offline market-data provider for local development and testing."""

    def __init__(self) -> None:
        self._catalog: List[Security] = [
            Security("AAPL", "Apple Inc.", "NASDAQ", "equity", "USD", True, self.provider_name),
            Security("MSFT", "Microsoft Corporation", "NASDAQ", "equity", "USD", True, self.provider_name),
            Security("NVDA", "NVIDIA Corporation", "NASDAQ", "equity", "USD", True, self.provider_name),
            Security("SHOP", "Shopify Inc.", "TSX", "equity", "CAD", True, self.provider_name),
            Security("BTCUSD", "Bitcoin / US Dollar", "CRYPTO", "crypto", "USD", True, self.provider_name),
        ]
        self._base_prices: Dict[str, Decimal] = {
            "AAPL": Decimal("230.00"),
            "MSFT": Decimal("420.00"),
            "NVDA": Decimal("140.00"),
            "SHOP": Decimal("115.00"),
            "BTCUSD": Decimal("92000.00"),
        }
        self._quote_prices = dict(self._base_prices)

    def set_price(self, symbol: str, last: str | Decimal | int | float) -> None:
        """Advance one simulated quote. Repeated reads observe the same price until the next update."""
        sym = symbol.strip().upper()
        if sym not in self._quote_prices:
            raise ValueError(f"Unknown simulated symbol: {sym}")
        price = Decimal(str(last))
        if not price.is_finite() or price <= Decimal("0.02"):
            raise ValueError("Simulated last price must exceed the two-cent half spread")
        self._quote_prices[sym] = price

    @property
    def provider_name(self) -> str:
        return "mock"

    def get_historical_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        sym = symbol.upper()
        if sym not in self._base_prices:
            return []

        base = self._base_prices[sym]
        step_ns = _TIMEFRAME_SECONDS[timeframe] * 1_000_000_000
        count = limit if limit is not None else 10
        end_ns = end_time.get() if end_time is not None else Time.from_iso("2026-11-27T20:00:00Z").get()
        start_ns = start_time.get() if start_time is not None else end_ns - (count - 1) * step_ns

        bars: List[MarketBar] = []
        current_ns = start_ns
        idx = 0
        while current_ns <= end_ns and len(bars) < count:
            drift = Decimal(idx) * Decimal("0.50")
            o = base + drift
            h = o + Decimal("1.25")
            l = o - Decimal("0.75")
            c = o + Decimal("0.40")
            bars.append(
                MarketBar(
                    symbol=sym,
                    timeframe=timeframe,
                    timestamp=Time(current_ns),
                    open=Money(o),
                    high=Money(h),
                    low=Money(l),
                    close=Money(c),
                    volume=Quantity(10000 + idx * 250),
                    source=self.provider_name,
                    exchange="NASDAQ" if sym != "SHOP" else "TSX",
                )
            )
            current_ns += step_ns
            idx += 1
        return bars

    def get_live_quote(self, symbol: str) -> Optional[Quote]:
        sym = symbol.upper()
        if sym not in self._base_prices:
            return None
        last = self._quote_prices[sym]
        return Quote(
            symbol=sym,
            timestamp=Time.now(),
            last=Money(last),
            bid=Money(last - Decimal("0.02")),
            ask=Money(last + Decimal("0.02")),
            bid_size=Quantity(200),
            ask_size=Quantity(300),
            source=self.provider_name,
        )

    def search_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        q = query.strip().lower()
        matches = []
        for sec in self._catalog:
            if asset_class and sec.asset_class.lower() != asset_class.lower():
                continue
            if q in sec.symbol.lower() or q in sec.name.lower():
                matches.append(sec)
        return matches[:limit]
