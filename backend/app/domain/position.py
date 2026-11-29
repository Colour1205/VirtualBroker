from __future__ import annotations

from typing import Dict, Optional

from backend.app.domain.order import Order
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.order_side import OrderSide
from backend.app.domain.value_objects.quantity import Quantity


class Position:
    """Stores filled order history, average cost basis, and current holding for a symbol."""

    SYMBOL: str
    history: Dict[str, Order]
    book_cost: Money
    realized_pnl: Money
    quantity: Quantity

    def __init__(self, symbol: str):
        self.SYMBOL = symbol.upper()
        self.history = {}
        self.book_cost = Money(0)
        self.realized_pnl = Money(0)
        self.quantity = Quantity(0)

    def add(self, order: Order) -> bool:
        """Add a filled order to the position and update average cost basis."""
        if not order.filled():
            return False

        self.history[order.order_id] = order

        if order.order_side == OrderSide.BUY:
            self.quantity = self.quantity + order.quantity
            self.book_cost = self.book_cost + order.amount
        else:
            avg_cost = self.get_average_price()
            if avg_cost is not None and self.quantity > 0:
                closed_qty = min(order.quantity.to_decimal(), self.quantity.to_decimal())
                cost_removed = avg_cost * closed_qty
                proceeds = (order.filled_price or order.limit_price or Money(0)) * closed_qty
                self.realized_pnl = self.realized_pnl + (proceeds - cost_removed)
                self.book_cost = self.book_cost - cost_removed
            else:
                self.book_cost = self.book_cost - order.amount
            self.quantity = self.quantity - order.quantity
            if self.quantity == 0:
                self.book_cost = Money(0)

        return True

    def get_position_type(self) -> Optional[str]:
        if self.quantity < 0:
            return "short"
        elif self.quantity > 0:
            return "long"
        return None

    def is_closed(self) -> bool:
        return self.quantity == 0

    def get_average_price(self) -> Optional[Money]:
        if self.quantity == 0:
            return None
        return self.book_cost / abs(self.quantity)

    def market_value(self, market_price: Optional[Money]) -> Optional[Money]:
        if market_price is not None:
            return market_price * self.quantity
        return None

    def unrealized_pnl(self, current_price: Money) -> Money:
        if self.is_closed():
            return Money(0)
        return (current_price * self.quantity) - self.book_cost
