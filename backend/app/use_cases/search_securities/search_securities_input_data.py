from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SearchSecuritiesInputData:
    """Input data for searching tradable securities by symbol or name."""

    query: str
    asset_class: Optional[str] = None
    limit: int = 20
    refresh_from_provider: bool = False
