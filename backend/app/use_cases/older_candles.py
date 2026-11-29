"""Candles older than the ones a chart already holds, so scrolling back can keep loading until the data runs out."""
import math

LONG = {"1d", "1w", "1mo", "1y"}
STEP_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}


def older_candles(feed, symbol: str, interval: str, before: int, have: int, count: int = 600) -> list[dict]:
    """Up to ``count`` finished candles that open before ``before``, oldest first; empty at the end of the data."""
    count = max(1, min(int(count), 2000))
    if interval in LONG:
        bars = feed.history(symbol, interval, int(have) + count)
        return [bar for bar in bars if bar["time"] < before][-count:]
    span = math.ceil(count * STEP_SECONDS[interval] * 3.8) + 4 * 86400  # sessions cover only part of the day
    try:
        bars = feed.history_range(symbol, interval, int(before) - span, int(before))
    except ValueError:
        return []
    return [bar for bar in bars if bar["time"] < before][-count:]
