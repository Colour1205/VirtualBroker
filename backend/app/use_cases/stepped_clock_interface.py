"""Moves a stepped simulation forward one minute. Real-time markets have no stepper."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class SteppedClockInterface(Protocol):
    def advance(self) -> int:
        """Move the market to the next minute and return its index."""
