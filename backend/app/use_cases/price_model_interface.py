"""The price generator behind the simulated market. See interface_adapters/market_data_providers/price_models.py
for the default implementation and how to add another. Developers only; nothing in the web app mentions it."""
from __future__ import annotations

from typing import Iterator, Protocol, runtime_checkable


@runtime_checkable
class PriceModelInterface(Protocol):
    name: str
    analytic_step_ms: int

    def price(self, symbol: str, abs_ms: int) -> float:
        """Price at one instant. Must be a pure function of its arguments so history never changes."""

    def ticks(self, symbol: str, first_ms: int, last_ms: int) -> Iterator[tuple[int, int, float]]:
        """``(epoch ms, minute index, price)`` for every millisecond in the range."""

    def minute_volume(self, symbol: str, minute: int) -> int:
        """Shares traded during one minute."""
