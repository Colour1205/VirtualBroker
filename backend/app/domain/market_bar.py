from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe


@dataclass(frozen=True)
class MarketBar:
    """Normalized OHLCV candlestick bar compatible with NoSQL time-series documents."""

    symbol: str
    timeframe: Timeframe
    timestamp: Time
    open: Money
    high: Money
    low: Money
    close: Money
    volume: Quantity
    source: str = "unknown"
    exchange: str = ""
    vwap: Optional[Money] = None

    def to_document(self) -> Dict[str, Any]:
        """Serialize into a MongoDB Time Series-compatible document shape."""
        doc: Dict[str, Any] = {
            "ts": self.timestamp.to_iso(),
            "ts_ns": self.timestamp.get(),
            "meta": {
                "symbol": self.symbol.upper(),
                "timeframe": self.timeframe.value,
                "source": self.source,
                "exchange": self.exchange,
            },
            "open": str(self.open.to_decimal()),
            "high": str(self.high.to_decimal()),
            "low": str(self.low.to_decimal()),
            "close": str(self.close.to_decimal()),
            "volume": str(self.volume.to_decimal()),
        }
        if self.vwap is not None:
            doc["vwap"] = str(self.vwap.to_decimal())
        return doc

    @classmethod
    def from_document(cls, doc: Dict[str, Any]) -> MarketBar:
        meta = doc["meta"]
        ts = Time(doc["ts_ns"]) if "ts_ns" in doc else Time.from_iso(doc["ts"])
        return cls(
            symbol=meta["symbol"].upper(),
            timeframe=Timeframe.from_str(meta["timeframe"]),
            timestamp=ts,
            open=Money(doc["open"]),
            high=Money(doc["high"]),
            low=Money(doc["low"]),
            close=Money(doc["close"]),
            volume=Quantity(doc["volume"]),
            source=meta.get("source", "unknown"),
            exchange=meta.get("exchange", ""),
            vwap=Money(doc["vwap"]) if doc.get("vwap") is not None else None,
        )
