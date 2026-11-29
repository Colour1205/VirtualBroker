"""Time-window arithmetic for the strategy lab. Pure functions on epoch seconds (UTC)."""
from __future__ import annotations

import random
from bisect import bisect_left

import re

PRESET_INTERVALS = ("1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w")
UNIT_MINUTES = {"m": 1, "h": 60, "d": 1440, "w": 10080}
_CANDLE = re.compile(r"(\d{1,4})([mhdw])")
INTERVALS = {name: int(_CANDLE.fullmatch(name)[1]) * UNIT_MINUTES[_CANDLE.fullmatch(name)[2]] for name in PRESET_INTERVALS}
MAX_BARS = 60_000
MIN_BARS = 20
DEFAULT_DURATION = 7 * 86_400


def interval_minutes(interval) -> int:
    """Candle size in minutes. Any whole number of minutes, hours, days or weeks works: 7m, 90m, 2h, 3d, 2w."""
    match = _CANDLE.fullmatch(interval) if isinstance(interval, str) else None
    if match is None or int(match[1]) < 1:
        raise ValueError("Unknown candle size. Use a whole number and m, h, d or w, like 5m, 4h, 1d or 2w")
    return int(match[1]) * UNIT_MINUTES[match[2]]


def interval_seconds(interval: str) -> int:
    return interval_minutes(interval) * 60


def describe_duration(seconds: float) -> str:
    seconds = int(seconds)
    for unit, size in (("day", 86_400), ("hour", 3_600), ("minute", 60)):
        if seconds >= size:
            count = seconds / size
            text = f"{count:.0f}" if count == int(count) or count >= 10 else f"{count:.1f}"
            return f"{text} {unit}" + ("" if text == "1" else "s")
    return f"{seconds} seconds"


def _window(start: int, end: int, step: int) -> dict:
    return {"start": int(start), "end": int(end), "duration": int(end - start), "bars": int((end - start) // step)}


def resolve_window(start=None, end=None, duration=None, *, interval: str, now: float,
                   default_duration: int = DEFAULT_DURATION, max_bars: int | None = MAX_BARS) -> dict:
    """Any two of start/end/duration fix the third; see the module tests for the defaults."""
    step = interval_seconds(interval)
    now = int(now)
    for label, value in (("start", start), ("end", end), ("duration", duration)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value != value):
            raise ValueError(f"The {label} must be a number")
    start = None if start is None else int(start)
    end = None if end is None else int(end)
    duration = None if duration is None else int(duration)
    if duration is not None and duration <= 0:
        raise ValueError("The period must be longer than zero")
    if start is not None and end is not None:
        pass
    elif start is not None and duration is not None:
        end = start + duration
    elif end is not None and duration is not None:
        start = end - duration
    elif start is not None:
        end = now
    elif end is not None:
        start = end - default_duration
    elif duration is not None:
        end = now
        start = end - duration
    else:
        end = now
        start = end - default_duration
    end = snap_down(min(end, now), step)  # candles from the future do not exist
    start = snap_up(start, step)  # only candles that open inside the window count
    if start >= end:
        raise ValueError("The start must be before the end, and the period cannot reach into the future")
    window = _window(start, end, step)
    if window["bars"] < MIN_BARS:
        raise ValueError(f"The period is too short: with {interval} candles it must be at least "
                         f"{describe_duration(MIN_BARS * step)} long ({MIN_BARS} candles)")
    if max_bars is not None and window["bars"] > max_bars:
        raise ValueError(f"The period is too long: with {interval} candles it can be at most "
                         f"{describe_duration(max_bars * step)}. Use a shorter period or larger candles")
    return window


def snap_down(ts: float, step: int) -> int:
    return int(ts // step * step)


def snap_up(ts: float, step: int) -> int:
    return -int(-ts // step * step)


def split_window(window: dict, ratio: float = 0.75, interval: str | None = None) -> tuple[dict, dict]:
    """Chronological (train, validation) split with the boundary on the candle grid."""
    if interval is not None:
        step = interval_seconds(interval)
    else:
        step = max(1, window["duration"] // window["bars"]) if window.get("bars") else 60
    if not 0 < ratio < 1:
        raise ValueError("The split must be between 0 and 1")
    start, end = window["start"], window["end"]
    boundary = snap_down(start + window["duration"] * ratio, step)
    boundary = max(start + step, min(boundary, end - step))
    if boundary <= start or boundary >= end:
        raise ValueError("The period is too short to split into training and validation")
    return _window(start, boundary, step), _window(boundary, end, step)


def warmup_start(start: int, interval: str, warmup_bars: int) -> int:
    return int(start - warmup_bars * interval_seconds(interval))


def index_at(bars: list[dict], ts: float) -> int:
    """Index of the first bar opening at or after ``ts`` (len(bars) when there is none)."""
    return bisect_left([b["time"] for b in bars], ts)


def slice_bars(bars: list[dict], start: float, end: float) -> list[dict]:
    """Bars whose open time falls in [start, end)."""
    return [b for b in bars if start <= b["time"] < end]


def random_slices(pool_start: int, pool_end: int, slice_seconds: int, count: int, seed: int,
                  interval: str = "1m") -> list[tuple[int, int]]:
    """``count`` equally long slices at random grid-aligned starts. Overlap is allowed."""
    step = interval_seconds(interval)
    length = max(step, snap_down(slice_seconds, step))
    first = snap_up(pool_start, step)
    last = snap_down(pool_end - length, step)
    if last < first:
        raise ValueError("The pool of history is shorter than one slice. Use a longer pool or a shorter slice")
    rng = random.Random(seed)
    slots = (last - first) // step
    return [(s, s + length) for s in (first + rng.randint(0, slots) * step for _ in range(count))]
