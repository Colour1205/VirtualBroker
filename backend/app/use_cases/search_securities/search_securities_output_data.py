from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from backend.app.domain.security import Security


@dataclass(frozen=True)
class SearchSecuritiesOutputData:
    """Output data returned from a security search."""

    securities: List[Security] = field(default_factory=list)
    from_cache: bool = False
    success: bool = True
    message: str = ""
