from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from backend.app.domain.market_bar import MarketBar
from backend.app.domain.value_objects.timeframe import Timeframe


@dataclass(frozen=True)
class GetHistoricalDataOutputData:
    """Output data returned after querying historical market bars."""

    symbol: str
    timeframe: Timeframe
    bars: List[MarketBar] = field(default_factory=list)
    from_cache: bool = False
    success: bool = True
    message: str = ""
