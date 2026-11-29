"""Strategy plugin API. A strategy is a standalone ``.py`` file that subclasses ``BaseStrategy``.

Strategies never import a broker or a database. They receive bars and a ``StrategyContext`` and
ask for market orders; the backtester (or later the paper/live runner) decides how to fill them.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Param:
    """A tunable strategy setting shown in the web app."""
    default: float
    min: float
    max: float
    step: float = 1
    label: str = ""

    @property
    def is_int(self) -> bool:
        return all(float(v).is_integer() for v in (self.default, self.min, self.step))

    def coerce(self, value: Any, name: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"Parameter {name} must be a number")
        try:
            number = float(value)
        except ValueError:
            raise ValueError(f"Parameter {name} must be a number") from None
        if number != number or not self.min <= number <= self.max:
            raise ValueError(f"Parameter {name} must be between {self.min:g} and {self.max:g}")
        return int(round(number)) if self.is_int else number


class StrategyContext(Protocol):
    """What ``on_bar`` can read and do. Market orders fill at the next bar's open, or at this bar's close with ``at_close=True``.
    ``set_exit`` keeps a stop and a take-profit on the open position."""
    index: int
    bar: dict
    bars: list[dict]
    cash: float
    position: float
    entry_price: float | None
    equity: float

    exits: dict | None

    def buy(self, fraction: float = 1.0, at_close: bool = False) -> None: ...
    def sell(self, fraction: float = 1.0, at_close: bool = False) -> None: ...
    def close(self, at_close: bool = False) -> None: ...
    def set_exit(self, stop: float | None = None, target: float | None = None) -> None: ...
    def clear_exit(self) -> None: ...


class BaseStrategy:
    name = "Unnamed strategy"
    description = ""
    params: dict[str, Param] = {}
    warmup = 0  # bars to skip before on_bar is first called

    def __init__(self, **overrides: Any):
        unknown = set(overrides) - set(self.params)
        if unknown:
            raise ValueError(f"Unknown parameter: {', '.join(sorted(unknown))}")
        self.p = {key: spec.coerce(overrides.get(key, spec.default), key) for key, spec in self.params.items()}

    def prepare(self, bars: list[dict]) -> None:
        """Compute indicator series once, up front. Indicators in ``sdk.indicators`` are causal."""

    def on_bar(self, ctx: StrategyContext) -> None:
        raise NotImplementedError
