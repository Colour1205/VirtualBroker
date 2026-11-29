"""Causal technical indicators on plain Python lists.

Every function returns a list the same length as its input. Positions without enough history are
``None``. The value at index ``i`` only uses data at or before ``i``, so it is safe to read
``series[ctx.index]`` inside a strategy without looking ahead.
"""
from __future__ import annotations

from math import sqrt
from typing import Optional, Sequence

Series = list[Optional[float]]


def sma(values: Sequence[float], period: int) -> Series:
    out: Series = [None] * len(values)
    total = 0.0
    for i, value in enumerate(values):
        total += value
        if i >= period:
            total -= values[i - period]
        if i >= period - 1:
            out[i] = total / period
    return out


def ema(values: Sequence[Optional[float]], period: int) -> Series:
    """Exponential average seeded with the simple average of the first ``period`` values."""
    out: Series = [None] * len(values)
    alpha = 2 / (period + 1)
    seed: list[float] = []
    previous: Optional[float] = None
    for i, value in enumerate(values):
        if value is None:
            continue
        if previous is None:
            seed.append(value)
            if len(seed) == period:
                previous = sum(seed) / period
                out[i] = previous
        else:
            previous = previous + alpha * (value - previous)
            out[i] = previous
    return out


def rsi(values: Sequence[float], period: int = 14) -> Series:
    """Wilder's relative strength index, 0 to 100."""
    out: Series = [None] * len(values)
    if len(values) <= period:
        return out
    gain = loss = 0.0
    for i in range(1, period + 1):
        change = values[i] - values[i - 1]
        gain += max(change, 0)
        loss += max(-change, 0)
    gain /= period
    loss /= period

    def strength(g: float, l: float) -> float:
        return 100.0 if l == 0 else 100 - 100 / (1 + g / l)

    out[period] = strength(gain, loss)
    for i in range(period + 1, len(values)):
        change = values[i] - values[i - 1]
        gain = (gain * (period - 1) + max(change, 0)) / period
        loss = (loss * (period - 1) + max(-change, 0)) / period
        out[i] = strength(gain, loss)
    return out


def macd(values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    """Return ``(macd_line, signal_line, histogram)``."""
    fast_line, slow_line = ema(values, fast), ema(values, slow)
    line: Series = [None if a is None or b is None else a - b for a, b in zip(fast_line, slow_line)]
    signal_line = ema(line, signal)
    hist: Series = [None if m is None or s is None else m - s for m, s in zip(line, signal_line)]
    return line, signal_line, hist


def bollinger(values: Sequence[float], period: int = 20, deviations: float = 2.0):
    """Return ``(middle, upper, lower)`` using population standard deviation."""
    middle = sma(values, period)
    upper: Series = [None] * len(values)
    lower: Series = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1:i + 1]
        mean = middle[i]
        spread = sqrt(sum((v - mean) ** 2 for v in window) / period) * deviations
        upper[i], lower[i] = mean + spread, mean - spread
    return middle, upper, lower


def highest(values: Sequence[float], period: int) -> Series:
    return [None if i < period - 1 else max(values[i - period + 1:i + 1]) for i in range(len(values))]


def lowest(values: Sequence[float], period: int) -> Series:
    return [None if i < period - 1 else min(values[i - period + 1:i + 1]) for i in range(len(values))]


def atr(bars: Sequence[dict], period: int = 14) -> Series:
    """Wilder's average true range from bar dictionaries with high, low and close."""
    out: Series = [None] * len(bars)
    ranges = []
    for i, bar in enumerate(bars):
        previous = bars[i - 1]["close"] if i else bar["close"]
        ranges.append(max(bar["high"] - bar["low"], abs(bar["high"] - previous), abs(bar["low"] - previous)))
    if len(bars) < period:
        return out
    value = sum(ranges[:period]) / period
    out[period - 1] = value
    for i in range(period, len(bars)):
        value = (value * (period - 1) + ranges[i]) / period
        out[i] = value
    return out
