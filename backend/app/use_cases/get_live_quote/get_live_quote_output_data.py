from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from backend.app.domain.quote import Quote


@dataclass(frozen=True)
class GetLiveQuoteOutputData:
    """Output data returned after querying a live quote."""

    quote: Optional[Quote]
    from_cache: bool = False
    success: bool = True
    message: str = ""
