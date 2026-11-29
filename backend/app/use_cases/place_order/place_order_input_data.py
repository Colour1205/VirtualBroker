from dataclasses import dataclass

from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.order_side import OrderSide
from backend.app.domain.value_objects.order_type import OrderType
from backend.app.domain.value_objects.quantity import Quantity


@dataclass(frozen=True)
class PlaceOrderInputData:
    user_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    quantity: Quantity
    limit_price: Money | None = None
    stop_price: Money | None = None
    request_id: str | None = None
