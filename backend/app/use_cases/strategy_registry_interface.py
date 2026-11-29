"""Where strategy plugins come from. ``StrategyRegistry`` loads them from the strategies folder; a test or another
deployment can supply a different source."""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable

from backend.app.sdk.base_strategy import BaseStrategy


@runtime_checkable
class StrategyRegistryInterface(Protocol):
    strategies: dict

    def create(self, strategy_id: str, params: Optional[dict] = None) -> BaseStrategy: ...

    def describe(self) -> dict: ...

    def source(self, strategy_id: str) -> str: ...

    def import_source(self, filename, source, overwrite: bool = False) -> dict: ...

    def reload(self) -> None: ...
