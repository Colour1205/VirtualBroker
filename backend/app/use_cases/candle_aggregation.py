"""Builds larger candles from 1-minute ones, so only the 1-minute data has to be stored."""
from __future__ import annotations

from typing import Iterable, Optional


def aggregate(bars_1m: Iterable[dict], step_minutes: int, *, until: Optional[int] = None, origin: int = 0) -> list[dict]:
    """Candles of ``step_minutes`` aligned to the epoch. With ``until``, candles that end after it are dropped
    because they are still forming and would change."""
    step = int(step_minutes) * 60
    if step < 60:
        raise ValueError("step_minutes must be at least 1")
    buckets: dict[int, dict] = {}
    for bar in sorted(bars_1m, key=lambda b: b["time"]):
        start = bar["time"] - (bar["time"] - origin) % step  # ``origin`` moves the grid, e.g. so weeks start on a Monday
        if until is not None and start + step > until:
            continue
        current = buckets.get(start)
        if current is None:
            buckets[start] = {"time": start, "open": bar["open"], "high": bar["high"], "low": bar["low"],
                              "close": bar["close"], "volume": bar["volume"]}
        else:
            current["high"] = max(current["high"], bar["high"])
            current["low"] = min(current["low"], bar["low"])
            current["close"] = bar["close"]
            current["volume"] += bar["volume"]
    return [buckets[start] for start in sorted(buckets)]
