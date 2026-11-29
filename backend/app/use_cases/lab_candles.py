"""Candles of any size for the strategy lab: built from the finest candles a market feed serves for that size."""
from __future__ import annotations

import math

from backend.app.backtesting.windows import interval_minutes
from backend.app.use_cases.candle_aggregation import aggregate

INTRADAY_BASES = (60, 30, 15, 5, 1)  # minutes; each one is a size every feed can give for a date range
DAY = 1440
WEEK = 7 * DAY
MONDAY = 4 * 86400  # epoch seconds of the first Monday, so week candles start on Mondays


def lab_candles(feed, symbol: str, interval: str, start_ts: int, end_ts: int) -> list[dict]:
    """Finished candles of ``interval`` opening in [start_ts, end_ts). Sizes below a day are aggregated from the
    largest intraday size that divides them evenly; a day or more from daily candles."""
    minutes = interval_minutes(interval)
    if minutes < DAY:
        base = next(size for size in INTRADAY_BASES if minutes % size == 0)
        rows = feed.history_range(symbol, f"{base}m" if base < 60 else "1h", start_ts, end_ts)
        return rows if base == minutes else aggregate(rows, minutes, until=int(feed.clock))
    wanted = math.ceil((feed.clock - start_ts) / 86400) + 10
    daily = [bar for bar in feed.history(symbol, "1d", wanted) if start_ts <= bar["time"] < end_ts and bar["time"] + 86400 <= feed.clock]
    if not daily:
        raise ValueError(f"No daily history for {symbol} in that period")
    if minutes == DAY:
        return daily
    return aggregate(daily, minutes, until=int(feed.clock), origin=MONDAY if minutes % WEEK == 0 else 0)
