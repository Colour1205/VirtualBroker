from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4

from .order import Order
from .portfolio import Portfolio
from .position import Position
from .value_objects.money import Money
from .value_objects.order_side import OrderSide
from .value_objects.order_status import OrderStatus
from .value_objects.order_type import OrderType
from .value_objects.quantity import Quantity


@dataclass
class PaperAccount:
    user_id: str
    balance: Money = field(default_factory=lambda: Money(0))
    orders: dict[str, Order] = field(default_factory=dict)
    fill_sequence: list[str] = field(default_factory=list)
    receipts: dict[str, dict] = field(default_factory=dict)

    def _receipt(self, key: str | None, terms: dict) -> dict | None:
        if key is None:
            return None
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Request ID must be a non-empty string")
        receipt = self.receipts.get(key)
        if receipt is not None and receipt["terms"] != terms:
            raise ValueError("Request ID already used with different terms")
        return receipt

    def transfer(self, amount: Money, *, deposit: bool, request_id: str | None) -> Money:
        if not amount.to_decimal().is_finite() or amount <= 0:
            raise ValueError("Transfer amount must be finite and positive")
        terms = {"transfer": "deposit" if deposit else "withdraw", "amount": str(amount.to_decimal().normalize())}
        receipt = self._receipt(request_id, terms)
        if receipt is not None:
            return Money(receipt["balance"])
        if not deposit and amount > self.balance:
            raise ValueError("Insufficient paper cash")
        self.balance = self.balance + amount if deposit else self.balance - amount
        if request_id is not None:
            self.receipts[request_id] = {"terms": terms, "balance": str(self.balance.to_decimal())}
        return self.balance

    def place(self, symbol: str, side: OrderSide, kind: OrderType, quantity: Quantity,
              limit: Money | None, stop: Money | None, request_id: str | None) -> Order:
        symbol = symbol.strip().upper()
        if not symbol:
            raise ValueError("Symbol is required")
        Order.validate_terms(kind, quantity, limit, stop)
        terms = {"symbol": symbol, "side": side.value, "type": kind.value,
                 "quantity": str(quantity.to_decimal().normalize()),
                 "limit": str(limit.to_decimal().normalize()) if limit else None,
                 "stop": str(stop.to_decimal().normalize()) if stop else None}
        receipt = self._receipt(request_id, terms)
        if receipt is not None:
            return self.order(receipt["order_id"])
        order = Order(self.user_id, symbol, side, kind, quantity, limit, stop, order_id=uuid4().hex)
        self.orders[order.order_id] = order
        if request_id is not None:
            self.receipts[request_id] = {"terms": terms, "order_id": order.order_id}
        return order

    def order(self, order_id: str) -> Order:
        if order_id not in self.orders:
            raise ValueError("Order not found in this paper account")
        return self.orders[order_id]

    def portfolio(self) -> Portfolio:
        portfolio = Portfolio()
        for order_id in self.fill_sequence:
            order = self.orders[order_id]
            position = portfolio.get_position(order.symbol)
            if position is None:
                position = Position(order.symbol)
                portfolio.add_position(position)
            position.add(order)
        return portfolio

    def fill(self, order: Order, price: Money) -> None:
        if order.order_status != OrderStatus.NEW:
            raise ValueError("Only open paper orders can be filled")
        notional = price * order.quantity
        if order.order_side == OrderSide.BUY:
            if notional > self.balance:
                raise ValueError("Insufficient paper cash")
            self.balance = self.balance - notional
        else:
            position = self.portfolio().get_position(order.symbol)
            if position is None or position.quantity < order.quantity:
                raise ValueError("Insufficient shares to sell")
            self.balance = self.balance + notional
        order.mark_filled(price, broker_order_id=f"paper-{order.order_id}")
        self.fill_sequence.append(order.order_id)

    def cancel(self, order_id: str, symbol: str) -> Order:
        order = self.order(order_id)
        if symbol and order.symbol != symbol.strip().upper():
            raise ValueError("Order symbol does not match")
        if order.filled():
            raise ValueError("A filled order cannot be cancelled")
        order.set_status(OrderStatus.CANCELLED)
        return order
