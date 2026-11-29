from typing import Protocol

from backend.app.domain.order import Order
from backend.app.domain.value_objects.money import Money


class BrokerExecutionAdapter(Protocol):
    def evaluate(self, order: Order) -> Money | None:
        """Evaluate a paper fill and latch any stop trigger, without external order submission."""
        ...
