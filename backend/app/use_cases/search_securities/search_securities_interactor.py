from __future__ import annotations

from backend.app.domain.Exceptions import MarketDataUnavailableError

from .search_securities_data_access_interface import SearchSecuritiesDataAccessInterface
from .search_securities_input_boundary import SearchSecuritiesInputBoundary
from .search_securities_input_data import SearchSecuritiesInputData
from .search_securities_output_boundary import SearchSecuritiesOutputBoundary
from .search_securities_output_data import SearchSecuritiesOutputData


class SearchSecuritiesInteractor(SearchSecuritiesInputBoundary):
    """Searches stored instruments first, falling back to the provider adapter and caching hits."""

    def __init__(
        self,
        presenter: SearchSecuritiesOutputBoundary,
        data_access: SearchSecuritiesDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def execute(self, request: SearchSecuritiesInputData) -> None:
        query = request.query.strip()
        if not query:
            self.presenter.present(
                SearchSecuritiesOutputData(securities=[], from_cache=False, success=False, message="Query cannot be empty")
            )
            return

        if not request.refresh_from_provider:
            stored = self.data_access.search_stored_securities(
                query=query,
                asset_class=request.asset_class,
                limit=request.limit,
            )
            if stored:
                self.presenter.present(
                    SearchSecuritiesOutputData(securities=stored, from_cache=True, success=True)
                )
                return

        try:
            fetched = self.data_access.search_provider_securities(
                query=query,
                asset_class=request.asset_class,
                limit=request.limit,
            )
        except MarketDataUnavailableError as exc:
            self.presenter.present(
                SearchSecuritiesOutputData(securities=[], from_cache=False, success=False, message=str(exc))
            )
            return

        if fetched:
            self.data_access.save_securities(fetched)

        self.presenter.present(
            SearchSecuritiesOutputData(
                securities=fetched,
                from_cache=False,
                success=True,
                message="" if fetched else f"No securities matched {query!r}",
            )
        )
