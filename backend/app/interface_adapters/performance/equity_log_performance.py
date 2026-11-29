from __future__ import annotations

from typing import Optional

from backend.app.use_cases.equity_log import EquityLog


class EquityLogPerformance:
    """Draws the portfolio graph from account values recorded as time passed, for markets with real prices."""

    def __init__(self, log: EquityLog, feed):
        self.log, self.feed = log, feed

    def performance(self, period: str, orders: list[dict], cash: str, equity: float) -> dict:
        return self.log.performance(period, self.feed.clock, equity)

    def sample(self, clock: int, equity: float) -> None:
        self.log.record(clock, equity)

    def legacy_execution_tick(self, order_id: str) -> Optional[int]:
        return None
