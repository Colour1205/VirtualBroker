from dataclasses import dataclass

from backend.app.domain.value_objects.money import Money
from backend.app.domain.value_objects.quantity import Quantity


@dataclass(frozen=True)
class EditOrderInputData:
    user_id: str
    order_id: str
    quantity: Quantity | None = None
    limit_price: Money | None = None
    stop_price: Money | None = None
