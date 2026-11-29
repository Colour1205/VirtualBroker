from __future__ import annotations

from backend.app.domain.Exceptions import MarketDataUnavailableError

from .get_live_quote_data_access_interface import GetLiveQuoteDataAccessInterface
from .get_live_quote_input_boundary import GetLiveQuoteInputBoundary
from .get_live_quote_input_data import GetLiveQuoteInputData
from .get_live_quote_output_boundary import GetLiveQuoteOutputBoundary
from .get_live_quote_output_data import GetLiveQuoteOutputData


class GetLiveQuoteInteractor(GetLiveQuoteInputBoundary):
    """Fetches a live quote via the swappable provider and persists it to NoSQL storage."""

    def __init__(
        self,
        presenter: GetLiveQuoteOutputBoundary,
        data_access: GetLiveQuoteDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def execute(self, request: GetLiveQuoteInputData) -> None:
        symbol = request.symbol.strip().upper()
        if not symbol:
            self.presenter.present(
                GetLiveQuoteOutputData(quote=None, from_cache=False, success=False, message="Symbol cannot be empty")
            )
            return

        if request.use_cached:
            cached = self.data_access.get_latest_stored_quote(symbol)
            if cached is not None:
                self.presenter.present(GetLiveQuoteOutputData(quote=cached, from_cache=True, success=True))
                return

        try:
            quote = self.data_access.fetch_live_quote(symbol)
        except MarketDataUnavailableError as exc:
            self.presenter.present(
                GetLiveQuoteOutputData(quote=None, from_cache=False, success=False, message=str(exc))
            )
            return

        if quote is None:
            self.presenter.present(
                GetLiveQuoteOutputData(
                    quote=None,
                    from_cache=False,
                    success=False,
                    message=f"No live quote available for {symbol}",
                )
            )
            return

        self.data_access.save_quote(quote)
        self.presenter.present(GetLiveQuoteOutputData(quote=quote, from_cache=False, success=True))
