from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.time import Time


@dataclass(frozen=True)
class Quote:
    """Normalized real-time quote / top-of-book tick."""

    symbol: str
    timestamp: Time
    last: Money
    bid: Optional[Money] = None
    ask: Optional[Money] = None
    bid_size: Optional[Quantity] = None
    ask_size: Optional[Quantity] = None
    source: str = "unknown"

    def to_document(self) -> Dict[str, Any]:
        doc: Dict[str, Any] = {
            "ts": self.timestamp.to_iso(),
            "ts_ns": self.timestamp.get(),
            "meta": {
                "symbol": self.symbol.upper(),
                "source": self.source,
            },
            "last": str(self.last.to_decimal()),
        }
        if self.bid is not None:
            doc["bid"] = str(self.bid.to_decimal())
        if self.ask is not None:
            doc["ask"] = str(self.ask.to_decimal())
        if self.bid_size is not None:
            doc["bid_size"] = str(self.bid_size.to_decimal())
        if self.ask_size is not None:
            doc["ask_size"] = str(self.ask_size.to_decimal())
        return doc

    @classmethod
    def from_document(cls, doc: Dict[str, Any]) -> Quote:
        meta = doc["meta"]
        ts = Time(doc["ts_ns"]) if "ts_ns" in doc else Time.from_iso(doc["ts"])
        return cls(
            symbol=meta["symbol"].upper(),
            timestamp=ts,
            last=Money(doc["last"]),
            bid=Money(doc["bid"]) if doc.get("bid") is not None else None,
            ask=Money(doc["ask"]) if doc.get("ask") is not None else None,
            bid_size=Quantity(doc["bid_size"]) if doc.get("bid_size") is not None else None,
            ask_size=Quantity(doc["ask_size"]) if doc.get("ask_size") is not None else None,
            source=meta.get("source", "unknown"),
        )
