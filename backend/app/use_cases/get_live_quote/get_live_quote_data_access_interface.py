from __future__ import annotations

from typing import Optional

from backend.app.domain.quote import Quote


class GetLiveQuoteDataAccessInterface:
    """Port abstracting live quote provider fetches and NoSQL tick persistence."""

    def fetch_live_quote(self, symbol: str) -> Optional[Quote]:
        raise NotImplementedError

    def save_quote(self, quote: Quote) -> None:
        raise NotImplementedError

    def get_latest_stored_quote(self, symbol: str) -> Optional[Quote]:
        raise NotImplementedError
