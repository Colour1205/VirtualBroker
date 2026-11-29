"""Parameter search: tune a strategy's Param values by scoring candidates on a training period."""
from __future__ import annotations

import itertools
import random
import time
from dataclasses import dataclass
from threading import Event
from typing import Callable

from backend.app.sdk.base_strategy import Param

AUTO_GRID_LIMIT = 300
MAX_GRID = 5_000
DEFAULT_ITERATIONS = 200
DEFAULT_MIN_TRADES = 5
PROFIT_FACTOR_CAP = 10.0
METHODS = ("auto", "grid", "random")


class LabCancelled(Exception):
    """Raised inside a lab run when its cancel event is set; the job manager reports "cancelled"."""


def _return_over_drawdown(m: dict) -> float:
    return m["total_return"] / max(abs(m["max_drawdown"]), 0.01)


OBJECTIVES: dict[str, Callable[[dict], float]] = {
    "sharpe": lambda m: m["sharpe"],
    "return": lambda m: m["total_return"],
    "return_over_drawdown": _return_over_drawdown,
    "profit_factor": lambda m: min(m["profit_factor"] or 0.0, PROFIT_FACTOR_CAP),
}


def score(metrics: dict, objective: str = "sharpe") -> float:
    if objective not in OBJECTIVES:
        raise ValueError("Unknown objective. Choose one of: " + ", ".join(OBJECTIVES))
    return float(OBJECTIVES[objective](metrics))


@dataclass(frozen=True)
class Axis:
    lo: float
    hi: float
    step: float
    is_int: bool
    default: float

    def clean(self, value: float):
        value = min(self.hi, max(self.lo, value))
        return int(round(value)) if self.is_int else round(value, 10)

    @property
    def values(self) -> list:
        count = int((self.hi - self.lo) / self.step + 1e-9)
        values = [self.clean(self.lo + i * self.step) for i in range(count + 1)]
        return list(dict.fromkeys(values))

    def snap(self, value: float):
        values = self.values
        return min(values, key=lambda v: abs(v - value))


class SearchSpace:
    """The varied parameters (axes) plus the fixed ones every candidate shares."""

    def __init__(self, axes: dict[str, Axis], fixed: dict, order: list[str]):
        self.axes, self.fixed, self.order = axes, fixed, order
        self._values = {key: axis.values for key, axis in axes.items()}

    @property
    def size(self) -> int:
        total = 1
        for values in self._values.values():
            total *= len(values)
        return total

    def assemble(self, varied: dict) -> dict:
        merged = {**self.fixed, **varied}
        return {key: merged[key] for key in self.order}

    def defaults(self) -> dict:
        return self.assemble({key: axis.snap(axis.default) for key, axis in self.axes.items()})

    def grid(self) -> list[dict]:
        keys = list(self.axes)
        return [self.assemble(dict(zip(keys, combo))) for combo in itertools.product(*self._values.values())]

    def sample(self, rng: random.Random) -> dict:
        return self.assemble({key: rng.choice(values) for key, values in self._values.items()})

    def neighbours(self, params: dict) -> list[tuple[str, int, dict]]:
        """(param, direction, params) for each varied param moved one step either way, one at a time."""
        found = []
        for key, axis in self.axes.items():
            for direction in (-1, 1):
                moved = axis.clean(params[key] + direction * axis.step)
                if moved != params[key]:
                    found.append((key, direction, {**params, key: moved}))
        return found


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        raise ValueError(f"{label} must be a number")
    return float(value)


def build_space(specs: dict[str, Param], base_params: dict, optimize: dict | None = None) -> SearchSpace:
    """``optimize`` maps param -> {min,max,step} (all optional); None means every param, {} none."""
    if optimize is None:
        optimize = {key: {} for key in specs}
    unknown = sorted(set(optimize) - set(specs))
    if unknown:
        raise ValueError(f"Unknown parameter: {', '.join(unknown)}")
    axes = {}
    for key, ranges in optimize.items():
        spec, ranges = specs[key], ranges or {}
        if not isinstance(ranges, dict):
            raise ValueError(f"The range for {key} must be an object with min, max and step")
        lo = _number(ranges.get("min", spec.min), f"The minimum of {key}")
        hi = _number(ranges.get("max", spec.max), f"The maximum of {key}")
        step = _number(ranges.get("step", spec.step), f"The step of {key}")
        lo, hi = max(lo, spec.min), min(hi, spec.max)
        if step <= 0:
            raise ValueError(f"The step of {key} must be greater than zero")
        if lo > hi:
            raise ValueError(f"The minimum of {key} cannot be above its maximum")
        is_int = spec.is_int and float(step).is_integer()
        axes[key] = Axis(lo, hi, step, is_int, spec.default)
    fixed = {key: base_params.get(key, spec.default) for key, spec in specs.items() if key not in axes}
    return SearchSpace(axes, fixed, list(specs))


def choose_method(space: SearchSpace, method: str, iterations: int) -> str:
    if method not in METHODS:
        raise ValueError("Unknown search method. Choose one of: " + ", ".join(METHODS))
    if method == "auto":
        return "grid" if space.size <= AUTO_GRID_LIMIT else "random"
    if method == "grid" and space.size > MAX_GRID:
        raise ValueError(f"That grid has {space.size} combinations; narrow the ranges or use random search")
    return method


def candidates_for(space: SearchSpace, method: str, iterations: int, seed: int) -> list[dict]:
    if method == "grid":
        return space.grid()
    wanted = min(iterations, space.size)
    rng = random.Random(seed)
    chosen = {tuple(space.defaults().items()): space.defaults()}
    attempts = 0
    while len(chosen) < wanted and attempts < wanted * 50:
        attempts += 1
        candidate = space.sample(rng)
        chosen.setdefault(tuple(candidate.items()), candidate)
    return list(chosen.values())


def optimise(space: SearchSpace, evaluate: Callable[[dict], dict], *, objective: str = "sharpe",
             method: str = "auto", iterations: int = DEFAULT_ITERATIONS, min_trades: int = DEFAULT_MIN_TRADES,
             seed: int = 0, progress: Callable[[int, int], None] | None = None,
             cancel: Event | None = None, evaluate_many: Callable[[list[dict]], list[dict]] | None = None,
             batch: int = 1) -> dict:
    """Score every candidate on the training period only. ``evaluate(params) -> metrics``.

    Returns {"method", "evaluated", "candidates"}; candidates are sorted best first and
    disqualified ones (too few trades) carry a score of -inf.
    """
    score({"sharpe": 0, "total_return": 0, "max_drawdown": 0, "profit_factor": 0}, objective)  # validates the name
    method = choose_method(space, method, iterations)
    candidates = candidates_for(space, method, iterations, seed)
    results = []
    step = max(1, batch) if evaluate_many is not None else 1
    for first in range(0, len(candidates), step):
        if cancel is not None and cancel.is_set():
            raise LabCancelled()
        wave = candidates[first:first + step]
        wave_metrics = evaluate_many(wave) if evaluate_many is not None else [evaluate(wave[0])]  # waves run on all cores
        for params, metrics in zip(wave, wave_metrics):
            value = score(metrics, objective) if metrics["trades"] >= min_trades else float("-inf")
            results.append({"params": params, "metrics": metrics, "score": value})
        if progress:
            progress(len(results), len(candidates))
        time.sleep(0)
    results.sort(key=lambda r: -r["score"])  # stable: ties keep evaluation order
    return {"method": method, "evaluated": len(results), "candidates": results}
