from __future__ import annotations

from typing import Optional

from backend.app.domain.value_objects.id import Id
from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.order_side import OrderSide
from backend.app.domain.value_objects.order_status import OrderStatus
from backend.app.domain.value_objects.order_type import OrderType
from backend.app.domain.value_objects.quantity import Quantity
from backend.app.domain.value_objects.time import Time


class Order:
    """Stores the attributes and execution state of a broker order."""

    def __init__(
        self,
        user_id: str,
        symbol: str,
        order_side: OrderSide,
        order_type: OrderType,
        quantity: Quantity,
        limit_price: Optional[Money] = None,
        stop_price: Optional[Money] = None,
        filled_price: Optional[Money] = None,
        order_id: Optional[str] = None,
        created_time: Optional[Time] = None,
        broker_order_id: Optional[str] = None,
    ):
        self._order_id = order_id or Id.generate()
        self._user_id = user_id
        self._symbol = symbol.upper()
        self._quantity = quantity
        self._order_side = order_side
        self._order_type = order_type
        self._limit_price = limit_price
        self._stop_price = stop_price
        self._filled_price = filled_price
        self._broker_order_id = broker_order_id
        self._time = created_time or Time.now()
        self._order_status = OrderStatus.NEW
        self.stop_triggered = False
        self.filled_time: Optional[Time] = None
        self.execution_quote_time: Optional[Time] = None

    @property
    def order_id(self) -> str:
        return self._order_id

    @property
    def user_id(self) -> str:
        return self._user_id

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def order_side(self) -> OrderSide:
        return self._order_side

    @property
    def order_type(self) -> OrderType:
        return self._order_type

    @property
    def time(self) -> Time:
        return self._time

    @property
    def quantity(self) -> Quantity:
        return self._quantity

    @property
    def limit_price(self) -> Optional[Money]:
        return self._limit_price

    @property
    def stop_price(self) -> Optional[Money]:
        return self._stop_price

    @property
    def filled_price(self) -> Optional[Money]:
        return self._filled_price

    @property
    def broker_order_id(self) -> Optional[str]:
        return self._broker_order_id

    @property
    def amount(self) -> Money:
        """Total notional value of the order using filled_price or limit_price."""
        unit_price = self._filled_price or self._limit_price or Money(0)
        return unit_price * self._quantity

    @property
    def order_status(self) -> OrderStatus:
        return self._order_status

    @order_status.setter
    def order_status(self, new_status: OrderStatus) -> None:
        self._order_status = new_status

    def set_status(self, new_status: OrderStatus) -> None:
        self._order_status = new_status

    def mark_filled(self, fill_price: Money, broker_order_id: Optional[str] = None) -> None:
        self._filled_price = fill_price
        if broker_order_id is not None:
            self._broker_order_id = broker_order_id
        self._order_status = OrderStatus.FILLED
        self.filled_time = Time.now()

    def edit_terms(self, quantity: Quantity, limit_price: Optional[Money], stop_price: Optional[Money]) -> None:
        if self.order_status != OrderStatus.NEW or self.stop_triggered:
            raise ValueError("Only an open, untriggered order can be edited")
        self.validate_terms(self.order_type, quantity, limit_price, stop_price)
        self._quantity = quantity
        self._limit_price = limit_price
        self._stop_price = stop_price

    @staticmethod
    def validate_terms(kind: OrderType, quantity: Quantity, limit: Optional[Money], stop: Optional[Money]) -> None:
        for value in (quantity, limit, stop):
            if value is not None and (not value.to_decimal().is_finite() or value <= 0):
                raise ValueError("Quantity and prices must be finite and positive")
        if kind.is_price_required() != (limit is not None):
            raise ValueError("Specify a limit price only for limit and stop-limit orders")
        if (kind in (OrderType.STOP, OrderType.STOP_LIMIT)) != (stop is not None):
            raise ValueError("Specify a stop price only for stop and stop-limit orders")

    def to_document(self) -> dict:
        return {
            "order_id": self.order_id, "user_id": self.user_id, "symbol": self.symbol,
            "side": self.order_side.value, "type": self.order_type.value, "status": self.order_status.value,
            "quantity": str(self.quantity.to_decimal()), "created_at": self.time.get(),
            "limit_price": str(self.limit_price.to_decimal()) if self.limit_price is not None else None,
            "stop_price": str(self.stop_price.to_decimal()) if self.stop_price is not None else None,
            "filled_price": str(self.filled_price.to_decimal()) if self.filled_price is not None else None,
            "filled_at": self.filled_time.get() if self.filled_time else None,
            "quote_time_ns": self.execution_quote_time.get() if self.execution_quote_time else None,
            "broker_order_id": self.broker_order_id, "stop_triggered": self.stop_triggered,
        }

    @classmethod
    def from_document(cls, doc: dict) -> Order:
        def price(field: str) -> Optional[Money]:
            return Money(doc[field]) if doc.get(field) is not None else None

        order = cls(
            doc["user_id"], doc["symbol"], OrderSide(doc["side"]), OrderType(doc["type"]),
            Quantity(doc["quantity"]), price("limit_price"), price("stop_price"), price("filled_price"),
            order_id=doc["order_id"], created_time=Time(doc["created_at"]), broker_order_id=doc.get("broker_order_id"),
        )
        order.order_status = OrderStatus(doc["status"])
        order.stop_triggered = doc.get("stop_triggered", False)
        order.filled_time = Time(doc["filled_at"]) if doc.get("filled_at") is not None else None
        if doc.get("quote_time_ns") is not None:
            order.execution_quote_time = Time(doc["quote_time_ns"])
        return order

    def get_id(self) -> str:
        return self._order_id

    def filled(self) -> bool:
        return self._order_status == OrderStatus.FILLED


class CreateOrder:
    def __init__(self) -> None:
        self._user_id: Optional[str] = None
        self._symbol: Optional[str] = None
        self._order_type: Optional[OrderType] = None
        self._order_side: Optional[OrderSide] = None
        self._quantity: Optional[Quantity] = None
        self._limit_price: Optional[Money] = None
        self._stop_price: Optional[Money] = None

    def user_id(self, user_id: str) -> CreateOrder:
        self._user_id = user_id
        return self

    def symbol(self, symbol: str) -> CreateOrder:
        self._symbol = symbol
        return self

    def order_type(self, order_type: OrderType) -> CreateOrder:
        self._order_type = order_type
        return self

    def order_side(self, order_side: OrderSide) -> CreateOrder:
        self._order_side = order_side
        return self

    def quantity(self, quantity: Quantity | int | float) -> CreateOrder:
        self._quantity = quantity if isinstance(quantity, Quantity) else Quantity(quantity)
        return self

    def limit_price(self, price: Money | int | float) -> CreateOrder:
        self._limit_price = price if isinstance(price, Money) else Money(price)
        return self

    def stop_price(self, price: Money | int | float) -> CreateOrder:
        self._stop_price = price if isinstance(price, Money) else Money(price)
        return self

    def create(self) -> Order:
        if not all([self._user_id, self._symbol, self._order_side, self._order_type, self._quantity is not None]):
            raise ValueError("user_id, symbol, order_side, order_type, and quantity are required")
        return Order(
            user_id=self._user_id,
            symbol=self._symbol,
            order_side=self._order_side,
            order_type=self._order_type,
            quantity=self._quantity,
            limit_price=self._limit_price,
            stop_price=self._stop_price,
        )
