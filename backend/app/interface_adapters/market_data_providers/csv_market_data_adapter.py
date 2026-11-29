from __future__ import annotations

import csv
from pathlib import Path
from typing import List, Optional

from backend.app.domain.market_bar import MarketBar
from backend.app.domain.quote import Quote
from backend.app.domain.security import Security
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe

from .market_data_provider_adapter import MarketDataProviderAdapter


class CsvMarketDataAdapter(MarketDataProviderAdapter):
    """
    Loads historical OHLCV bars from local CSV files named `<SYMBOL>_<TIMEFRAME>.csv`
    with columns: timestamp,open,high,low,close,volume.
    Ideal for offline backtesting and swapping in downloaded datasets.
    """

    def __init__(self, csv_dir: str | Path) -> None:
        self._csv_dir = Path(csv_dir)

    @property
    def provider_name(self) -> str:
        return "csv"

    def get_historical_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
    ) -> List[MarketBar]:
        path = self._csv_dir / f"{symbol.upper()}_{timeframe.value}.csv"
        if not path.exists():
            return []

        bars: List[MarketBar] = []
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                ts = Time.from_iso(row["timestamp"])
                if start_time is not None and ts < start_time:
                    continue
                if end_time is not None and end_time < ts:
                    continue
                bars.append(
                    MarketBar(
                        symbol=symbol.upper(),
                        timeframe=timeframe,
                        timestamp=ts,
                        open=Money(row["open"]),
                        high=Money(row["high"]),
                        low=Money(row["low"]),
                        close=Money(row["close"]),
                        volume=Quantity(row["volume"]),
                        source=self.provider_name,
                    )
                )
        bars.sort(key=lambda b: b.timestamp.get())
        return bars[:limit] if limit is not None else bars

    def get_live_quote(self, symbol: str) -> Optional[Quote]:
        bars = self.get_historical_bars(symbol, Timeframe.M1) or self.get_historical_bars(symbol, Timeframe.D1)
        if not bars:
            return None
        latest = bars[-1]
        return Quote(symbol=latest.symbol, timestamp=latest.timestamp, last=latest.close, source=self.provider_name)

    def search_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        if not self._csv_dir.exists():
            return []
        q = query.strip().upper()
        seen = set()
        results: List[Security] = []
        for csv_file in sorted(self._csv_dir.glob("*.csv")):
            symbol = csv_file.stem.split("_")[0].upper()
            if q in symbol and symbol not in seen:
                seen.add(symbol)
                results.append(Security(symbol=symbol, name=symbol, exchange="LOCAL", source=self.provider_name))
        return results[:limit]
