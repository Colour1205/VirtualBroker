from __future__ import annotations

from typing import Dict, Optional

from backend.app.domain.position import Position
from backend.app.domain.value_objects.money import Money


class Portfolio:
    """Pure entity: manages positions (symbol -> Position)."""

    def __init__(self) -> None:
        self.positions: Dict[str, Position] = {}

    def get_market_value(self, market_prices: Dict[str, Money]) -> Money:
        total = Money(0)
        for symbol, pos in self.positions.items():
            price = market_prices.get(symbol)
            if price is None:
                continue
            mv = pos.market_value(price)
            if mv is not None:
                total = total + mv
        return total

    def get_unrealized_pnl(self, market_prices: Dict[str, Money]) -> Money:
        total = Money(0)
        for symbol, pos in self.positions.items():
            price = market_prices.get(symbol)
            if price is None:
                continue
            total = total + pos.unrealized_pnl(price)
        return total

    def add_position(self, position: Position) -> None:
        if position.SYMBOL in self.positions:
            return
        self.positions[position.SYMBOL] = position

    def get_position(self, symbol: str) -> Optional[Position]:
        return self.positions.get(symbol.upper())
