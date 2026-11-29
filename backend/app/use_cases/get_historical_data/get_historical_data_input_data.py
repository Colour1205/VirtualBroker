from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe


@dataclass(frozen=True)
class GetHistoricalDataInputData:
    """Input data for retrieving historical OHLCV bars."""

    symbol: str
    timeframe: Timeframe = Timeframe.D1
    start_time: Optional[Time] = None
    end_time: Optional[Time] = None
    limit: Optional[int] = None
    refresh_from_provider: bool = False
