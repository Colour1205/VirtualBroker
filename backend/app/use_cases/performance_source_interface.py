"""Where the portfolio graph comes from. A simulated market can rebuild it from its own price tape; a real market
has to be sampled as time passes. Each way is one implementation of this interface."""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class PerformanceSourceInterface(Protocol):
    def performance(self, period: str, orders: list[dict], cash: str, equity: float) -> dict:
        """{"period", "points": [{"time", "pnl"}], "change", "equity", "percent"} for the chosen window."""

    def sample(self, clock: int, equity: float) -> None:
        """Record the account's value now. Sources that rebuild history ignore this."""

    def legacy_execution_tick(self, order_id: str) -> Optional[int]:
        """The minute an old order without a stored fill time executed, if it can be recovered."""
