from __future__ import annotations

from typing import List, Optional

from backend.app.domain.security import Security


class SearchSecuritiesDataAccessInterface:
    """Port abstracting instrument metadata storage and swappable provider search."""

    def search_stored_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        raise NotImplementedError

    def save_securities(self, securities: List[Security]) -> int:
        raise NotImplementedError

    def search_provider_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
    ) -> List[Security]:
        raise NotImplementedError
