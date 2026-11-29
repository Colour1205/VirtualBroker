"""Builds the trading session for one mode. The hub only knows this interface, so adding a mode means adding a
builder, not editing the hub (open for extension, closed for modification)."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class SessionBuilderInterface(Protocol):
    mode: str

    def build(self):
        """Return a ready ``TradingSession`` whose ``threads`` are not yet started.

        Raise ``ConnectionError`` if the market or broker cannot be reached."""
