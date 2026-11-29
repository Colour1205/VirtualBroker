from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict


@dataclass(frozen=True)
class Security:
    """Tradable instrument metadata stored in the NoSQL instruments collection."""

    symbol: str
    name: str
    exchange: str
    asset_class: str = "equity"
    currency: str = "USD"
    tradable: bool = True
    source: str = "unknown"

    def to_document(self) -> Dict[str, Any]:
        return {
            "_id": f"{self.exchange.upper()}:{self.symbol.upper()}",
            "symbol": self.symbol.upper(),
            "name": self.name,
            "exchange": self.exchange.upper(),
            "asset_class": self.asset_class,
            "currency": self.currency.upper(),
            "tradable": self.tradable,
            "source": self.source,
        }

    @classmethod
    def from_document(cls, doc: Dict[str, Any]) -> Security:
        return cls(
            symbol=doc["symbol"].upper(),
            name=doc["name"],
            exchange=doc["exchange"].upper(),
            asset_class=doc.get("asset_class", "equity"),
            currency=doc.get("currency", "USD").upper(),
            tradable=bool(doc.get("tradable", True)),
            source=doc.get("source", "unknown"),
        )
