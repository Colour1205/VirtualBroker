"""Pluggable price generators for the real-time simulation. This is a developer seam: nothing in the web app
or the API refers to it.

A model answers one question, "what is the price of this symbol at this instant?". The simulation builds ticks,
candles and quotes from that answer, so any model that follows the contract below works without touching the rest.

Contract
- ``price(symbol, abs_ms)`` must be a pure function of its arguments: the same symbol and millisecond always give the
  same price, in any order and from any process. That is what keeps old candles from changing after they are drawn.
- Prices are positive and rounded to cents.
- ``bases`` holds each symbol's nominal starting price in dollars. Models that need a per-minute drift curve can use
  ``minute_anchor(symbol, minute)``; others may ignore it.

To add a model: subclass ``PriceModel``, give it a unique ``name``, decorate it with ``@register_price_model``, then
select it with ``VB_PRICE_MODEL=<name>`` or ``python -m backend.server --price-model <name>``.
"""
from __future__ import annotations

import zlib
from functools import lru_cache
from random import Random
from typing import Callable, Iterator

MINUTE_MS = 60_000
DEFAULT_MODEL = "market_like"
PRICE_MODELS: dict[str, type["PriceModel"]] = {}


@lru_cache(maxsize=262144)
def _default_volume(symbol: str, minute: int) -> int:
    return Random(f"bar:{symbol}:{minute}").randint(1600, 30000)


class PriceModel:
    name = "base"
    analytic_step_ms = 5000  # sampling step used to estimate the high and low of minutes nobody watched

    def __init__(self, bases: dict[str, float], start_time: int, minute_anchor: Callable[[str, int], float]):
        self.bases, self.start_time, self.minute_anchor = bases, start_time, minute_anchor

    def price(self, symbol: str, abs_ms: int) -> float:
        raise NotImplementedError

    def ticks(self, symbol: str, first_ms: int, last_ms: int) -> Iterator[tuple[int, int, float]]:
        """Yield ``(epoch ms, minute index, price)`` for every millisecond. Override only to make this faster."""
        origin = self.start_time * 1000
        for t in range(first_ms, last_ms + 1):
            yield t, (t - origin) // MINUTE_MS, self.price(symbol, t)

    def minute_volume(self, symbol: str, minute: int) -> int:
        """Shares traded in one minute, spread evenly over its ticks."""
        return _default_volume(symbol, minute)


def register_price_model(cls: type[PriceModel]) -> type[PriceModel]:
    PRICE_MODELS[cls.name] = cls
    return cls


def resolve_price_model(spec) -> type[PriceModel]:
    """Accept a registered name, a PriceModel subclass, or ``None`` for the default."""
    if spec is None or spec == "":
        spec = DEFAULT_MODEL
    if isinstance(spec, str):
        if spec not in PRICE_MODELS:
            raise ValueError(f"Unknown price model {spec!r}. Available: {', '.join(sorted(PRICE_MODELS))}")
        return PRICE_MODELS[spec]
    if isinstance(spec, type) and issubclass(spec, PriceModel):
        return spec
    raise ValueError("A price model must be a registered name or a PriceModel subclass")


# --- the default model ---

_MASK = (1 << 64) - 1
# (noise wavelength in ms, amplitude as a fraction of the base price): slow drift down to millisecond jitter.
SCALES = ((20_000, 3.5e-4), (5_000, 2.8e-4), (1_000, 2.0e-4), (200, 1.2e-4), (40, 8e-5), (8, 5e-5))


def _mix(x: int) -> int:
    x = (x + 0x9E3779B97F4A7C15) & _MASK
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _MASK
    return x ^ (x >> 31)


@lru_cache(maxsize=1 << 18)
def _unit(seed: int, index: int) -> float:
    """Deterministic pseudo-random value in [-1, 1) for a noise lattice point."""
    return _mix(_mix(seed) ^ (index & _MASK)) / 2**63 - 1.0


@register_price_model
class BridgedNoiseModel(PriceModel):
    """Per-minute anchor prices joined by a straight line plus multi-scale noise pinned to zero at both anchors,
    so every minute starts exactly where the previous one ended."""
    name = "bridged_noise"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._seeds: dict[str, tuple] = {}

    def _seed(self, symbol: str) -> tuple:
        if symbol not in self._seeds:
            self._seeds[symbol] = tuple(zlib.crc32(f"{symbol}:{scale}".encode()) for scale, _ in SCALES)
        return self._seeds[symbol]

    def _jitter(self, symbol: str, abs_ms: int) -> float:
        total = 0.0
        for (scale, amplitude), seed in zip(SCALES, self._seed(symbol)):
            index, rest = divmod(abs_ms, scale)
            left = _unit(seed, index)
            total += amplitude * (left + rest / scale * (_unit(seed, index + 1) - left))
        return total

    @lru_cache(maxsize=65536)
    def _edges(self, symbol: str, minute: int) -> tuple:
        start = self.start_time * 1000 + minute * MINUTE_MS
        return self._jitter(symbol, start), self._jitter(symbol, start + MINUTE_MS)

    def price(self, symbol: str, abs_ms: int) -> float:
        minute, offset = divmod(abs_ms - self.start_time * 1000, MINUTE_MS)
        first, last = self.minute_anchor(symbol, minute), self.minute_anchor(symbol, minute + 1)
        left, right = self._edges(symbol, minute)
        fraction = offset / MINUTE_MS
        bridge = self._jitter(symbol, abs_ms) - (left + (right - left) * fraction)
        return round(first + (last - first) * fraction + bridge * self.bases[symbol], 2)

    def ticks(self, symbol: str, first_ms: int, last_ms: int):
        """Same values as ``price``, computed faster by walking the noise lattice in order."""
        origin, base, seeds = self.start_time * 1000, self.bases[symbol], self._seed(symbol)
        t = first_ms
        while t <= last_ms:
            minute, offset = divmod(t - origin, MINUTE_MS)
            minute_start = origin + minute * MINUTE_MS
            stop = min(MINUTE_MS, last_ms - minute_start + 1)
            first, last = self.minute_anchor(symbol, minute), self.minute_anchor(symbol, minute + 1)
            left, right = self._edges(symbol, minute)
            lattice = [None] * len(SCALES)
            for o in range(offset, stop):
                abs_ms, noise = minute_start + o, 0.0
                for j, (scale, amplitude) in enumerate(SCALES):
                    index, rest = divmod(abs_ms, scale)
                    cell = lattice[j]
                    if cell is None or cell[0] != index:
                        cell = lattice[j] = (index, _unit(seeds[j], index), _unit(seeds[j], index + 1))
                    noise += amplitude * (cell[1] + rest / scale * (cell[2] - cell[1]))
                fraction = o / MINUTE_MS
                yield abs_ms, minute, round(first + (last - first) * fraction
                                            + (noise - (left + (right - left) * fraction)) * base, 2)
            t = minute_start + stop


# --- a model that behaves like real intraday data ---
# Designed with reference to a draft from Gemini. Reviewed and reworked: volatility is applied per bridge cell (so it
# changes how far the price wanders, not where the price level sits), momentum bursts and jumps fade smoothly instead of
# cutting off, the minute anchors are ignored (they are prices, the draft read them as returns), and results are cached
# per cell so evaluating a millisecond costs microseconds instead of a hundred.

import math  # noqa: E402

_DAY_MS, _HOUR_MS, _SESSION_MS = 86_400_000, 3_600_000, 23_400_000
_TWO_PI = 2.0 * math.pi
_INV_2_53 = 1.0 / (1 << 53)
_TAGS = {name: i + 1 for i, name in enumerate(("day", "bridge", "regime", "jump", "burst", "reversion", "bounce", "volume"))}


def _h(seed: int, tag: str, a: int, b: int = 0) -> int:
    h = _mix(seed ^ ((_TAGS[tag] * 0x9E3779B97F4A7C15) & _MASK))
    h = _mix(h ^ (a & _MASK))
    return _mix(h ^ (b & _MASK)) if b else h


def _u01(h: int) -> float:
    return ((h >> 11) + 0.5) * _INV_2_53  # strictly inside (0, 1), safe for log


@lru_cache(maxsize=1 << 19)
def _normal(seed: int, tag: str, a: int, b: int = 0) -> float:
    h1 = _h(seed, tag, a, b)
    return math.sqrt(-2.0 * math.log(_u01(h1))) * math.cos(_TWO_PI * _u01(_mix(h1)))


@lru_cache(maxsize=1 << 19)
def _student_t4(seed: int, tag: str, a: int, b: int = 0) -> float:
    """Unit-variance Student-t with 4 degrees of freedom: fat tails, capped at 8 standard deviations."""
    h1 = _h(seed, tag, a, b)
    h2 = _mix(h1)
    h3 = _mix(h2)
    z = math.sqrt(-2.0 * math.log(_u01(h1))) * math.cos(_TWO_PI * _u01(h2))
    chi2 = -2.0 * math.log(_u01(h3) * _u01(_mix(h3)))
    return max(-8.0, min(8.0, math.sqrt(2.0) * z / math.sqrt(max(chi2, 1e-3))))


def _smoothstep(x: float) -> float:
    return x * x * (3.0 - 2.0 * x)


def _activity(rel_ms: int) -> float:
    """U-shaped intraday activity: busy near each session's open and close, quiet in the middle."""
    s = (rel_ms % _SESSION_MS) / _SESSION_MS
    return 0.65 + 0.95 * math.exp(-7.5 * s) + 0.70 * math.exp(-6.0 * (1.0 - s))


def _smooth_normal(seed: int, tag: str, scale: int, t_units: float) -> float:
    i = math.floor(t_units)
    left = _normal(seed, tag, scale, i)
    return left + (_normal(seed, tag, scale, i + 1) - left) * _smoothstep(t_units - i)


@register_price_model
class MarketLikeModel(PriceModel):
    name = "market_like"
    analytic_step_ms = 10_000  # this model costs more per sample, and unwatched history needs less detail

    DAILY_SIGMA = 0.016  # typical one-day move before activity and volatility regimes
    MAX_EXCURSION = 0.145  # soft bound on the log distance from the base price
    DEPTH = 15  # bridge levels down to about 2.6 s; finer wiggle comes from the other terms
    JUMP_DECAY_MS = 20 * 60_000

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._start_ms = self.start_time * 1000
        self._seeds: dict[str, int] = {}

    def _seed(self, symbol: str) -> int:
        if symbol not in self._seeds:
            self._seeds[symbol] = (zlib.crc32(symbol.encode()) << 32) | zlib.crc32(symbol[::-1].encode())
        return self._seeds[symbol]

    # volatility regimes: slow, medium and fast factors that persist, so calm and turbulent stretches cluster
    @lru_cache(maxsize=1 << 18)
    def _regime(self, seed: int, rel_ms: int) -> float:
        log_vol = (0.35 * _smooth_normal(seed, "regime", 1, rel_ms / 7_200_000.0)
                   + 0.28 * _smooth_normal(seed, "regime", 2, rel_ms / 1_200_000.0)
                   + 0.18 * _smooth_normal(seed, "regime", 3, rel_ms / 120_000.0))
        return math.exp(max(-1.05, min(1.10, log_vol)))

    def _vol(self, seed: int, rel_ms: int) -> float:
        return _activity(rel_ms) * self._regime(seed, rel_ms)

    @lru_cache(maxsize=1 << 18)
    def _coefficient(self, seed: int, day: int, level: int, cell: int) -> float:
        """How far this bridge cell bows away from the straight line, set by the volatility at the cell's centre."""
        centre = day * _DAY_MS + int((cell + 0.5) / (1 << level) * _DAY_MS)
        draw = _normal if level < 3 else _student_t4
        shock = draw(seed, "bridge", day, (level << 24) | cell)
        return self.DAILY_SIGMA * 0.5 * 2.0 ** (-level / 2) * self._vol(seed, centre) * shock

    def _day_anchor(self, seed: int, day: int) -> float:
        return 0.0 if day == 0 else 0.03 * _normal(seed, "day", day)

    @lru_cache(maxsize=1 << 16)
    def _jump(self, seed: int, hour: int):
        """At most one jump per hour: (millisecond since start, signed size), or None."""
        roll = _h(seed, "jump", hour, 1)
        if _u01(roll) >= 0.25:
            return None
        size = max(-0.015, min(0.015, 0.0022 * _student_t4(seed, "jump", hour, 2)))
        return hour * _HOUR_MS + int(_u01(_mix(roll)) * _HOUR_MS), size

    def _jumps(self, seed: int, rel_ms: int) -> float:
        """Sudden moves that fade over about twenty minutes, so nothing resets at midnight."""
        hour, total = rel_ms // _HOUR_MS, 0.0
        for h in (hour - 3, hour - 2, hour - 1, hour):
            jump = self._jump(seed, h)
            if jump is not None and jump[0] <= rel_ms:
                total += jump[1] * math.exp(-(rel_ms - jump[0]) / self.JUMP_DECAY_MS)
        return total

    @lru_cache(maxsize=1 << 16)
    def _burst(self, seed: int, bucket: int):
        """A directional order-flow sweep that starts somewhere inside a two-minute bucket."""
        roll = _h(seed, "burst", bucket, 1)
        if _u01(roll) >= 0.16:
            return None
        start = bucket * 120_000 + int(_u01(_mix(roll)) * 120_000)
        duration = 20_000 + int(_u01(_mix(_mix(roll))) * 70_000)
        amount = (0.0012 + 0.0028 * _u01(_mix(_mix(_mix(roll))))) * min(self._vol(seed, start), 2.0)
        return start, duration, amount if roll & 1 else -amount

    def _bursts(self, seed: int, rel_ms: int) -> float:
        """Momentum: a sweep ramps up, then fully fades over the same time again."""
        bucket, total = rel_ms // 120_000, 0.0
        for b in (bucket - 1, bucket):
            burst = self._burst(seed, b)
            if burst is None:
                continue
            start, duration, amount = burst
            elapsed = rel_ms - start
            if 0 < elapsed < 2 * duration:
                total += amount * (_smoothstep(elapsed / duration) if elapsed < duration else 1.0 - _smoothstep(elapsed / duration - 1.0))
        return total

    def _reversion(self, seed: int, rel_ms: int) -> float:
        """Negatively autocorrelated wiggle over one to two seconds, like the order book refilling."""
        second = rel_ms // 1000
        wave = (_normal(seed, "reversion", second + 1) - _normal(seed, "reversion", second)) * math.sin(math.pi * (rel_ms % 1000) / 1000.0)
        return 0.00018 * self._regime(seed, second * 1000) * wave

    def _bounce(self, seed: int, base: float, rel_ms: int) -> float:
        """Trade prints alternating between the bid and the ask every ~250 ms, in dollars."""
        tick = rel_ms // 250
        sign = (1.0 if tick & 1 == 0 else -1.0) * (1.0 if _u01(_h(seed, "bounce", tick)) < 0.72 else -1.0)
        return sign * max(0.005, min(0.03, base * 0.00012))

    def _bridge(self, seed: int, day: int, fraction: float) -> float:
        start, end = self._day_anchor(seed, day), self._day_anchor(seed, day + 1)
        value = start + (end - start) * fraction
        for level in range(self.DEPTH):
            scaled = fraction * (1 << level)
            cell = int(scaled)
            local = scaled - cell
            value += self._coefficient(seed, day, level, cell) * (2.0 * local if local < 0.5 else 2.0 * (1.0 - local))
        return value

    def price(self, symbol: str, abs_ms: int) -> float:
        base, seed, rel = self.bases[symbol], self._seed(symbol), abs_ms - self._start_ms
        day, in_day = divmod(rel, _DAY_MS)
        move = (self._bridge(seed, day, in_day / _DAY_MS) + self._jumps(seed, rel)
                + self._bursts(seed, rel) + self._reversion(seed, rel))
        bound = self.MAX_EXCURSION
        mid = base * math.exp(bound * math.tanh(move / bound))
        return max(0.01, round(mid + self._bounce(seed, base, rel), 2))

    def minute_volume(self, symbol: str, minute: int) -> int:
        """U-shaped through each session, higher when volatility is, with per-minute bursts."""
        seed, rel = self._seed(symbol), minute * 60_000
        busy = _activity(rel) * (0.55 + 0.45 * self._regime(seed, rel))
        return max(1600, min(30000, int(round(4800.0 * busy * math.exp(0.35 * _normal(seed, "volume", minute))))))
