from dataclasses import dataclass

from backend.app.domain.order import Order


@dataclass(frozen=True)
class GetOrderDetailsOutputData:
    order: Order
