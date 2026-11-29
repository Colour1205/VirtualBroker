from __future__ import annotations

from typing import Optional

from backend.app.terminal_performance import legacy_timeline, performance


class SimulatedTapePerformance:
    """Rebuilds the portfolio graph from the fill ledger and the simulation's own price tape."""

    def __init__(self, store, feed, broker):
        self.feed = feed
        self.legacy = legacy_timeline(store, feed, broker.get_order_history())

    def performance(self, period: str, orders: list[dict], cash: str, equity: float) -> dict:
        return performance(self.feed, orders, self.legacy["start"], period, cash)

    def sample(self, clock: int, equity: float) -> None:
        pass  # the tape can always be replayed, so nothing needs recording

    def legacy_execution_tick(self, order_id: str) -> Optional[int]:
        return self.legacy["ticks"].get(order_id)
