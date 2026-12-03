"""Where option chains come from. The web layer and the chart only see this interface."""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class OptionsProviderInterface(Protocol):
    def chain(self, symbol: str, expiry: Optional[str] = None, width: float = 0.12, fresh: bool = False) -> dict:
        """One expiry of a chain around the current price.

        {"symbol", "spot", "expiry" (YYYYMMDD), "expirations": [YYYYMMDD, ...], "years", "asof", "source", "rows":
        [{"strike", "call": {bid, ask, last, close, iv, delta, gamma, oi, volume}, "put": {...}}], "summary": {atm_iv,
        call_wall, put_wall, max_pain, put_call_oi, expected_move, ...}}. ``width`` is the fraction of the price to cover on
        each side; ``fresh`` skips any recent copy. Raises ValueError for an unknown symbol and ConnectionError when the market cannot be reached."""

    def levels(self, symbol: str, count: int = 4, width: float = 0.12, fresh: bool = False) -> dict:
        """Strike levels merged over the nearest ``count`` expiries (see ``option_levels.build_levels``)."""

    def history(self, symbol: str, start_ts: int, end_ts: int) -> list[dict]:
        """Summaries recorded earlier (atm_iv, walls, ...), oldest first. Empty where nothing is recorded."""
