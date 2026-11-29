"""The account and order surface a trading session depends on. ``BrokerAPI`` (simulated ledger) and ``LiveBroker``
(real orders through Interactive Brokers) both provide it."""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable

from backend.app.domain.order import Order
from backend.app.domain.portfolio import Portfolio
from backend.app.domain.value_objects.money import Money


@runtime_checkable
class TradingBrokerInterface(Protocol):
    @property
    def balance(self) -> Money: ...

    @property
    def portfolio(self) -> Portfolio: ...

    def place_order(self, symbol: str, side, quantity, *, order_type="market", limit_price=None, stop_price=None,
                    request_id: Optional[str] = None) -> Order:
        """Record an order. Nothing is sent to a venue until ``execute_order``."""

    def execute_order(self, order_id: str) -> Order: ...

    def cancel_order(self, order_id: str) -> None: ...

    def get_order_history(self) -> tuple[Order, ...]: ...
