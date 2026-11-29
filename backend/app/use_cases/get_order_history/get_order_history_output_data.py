from dataclasses import dataclass

from backend.app.domain.order import Order


@dataclass(frozen=True)
class GetOrderHistoryOutputData:
    orders: tuple[Order, ...]
