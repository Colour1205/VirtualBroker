from __future__ import annotations

from typing import Optional

from backend.app.domain.value_objects.time import Time
from backend.app.domain.value_objects.timeframe import Timeframe
from backend.app.interface_adapters.presenters.market_data_presenters import (
    GetHistoricalDataPresenter,
    GetLiveQuotePresenter,
    SearchSecuritiesPresenter,
)
from backend.app.use_cases.get_historical_data.get_historical_data_input_boundary import (
    GetHistoricalDataInputBoundary,
)
from backend.app.use_cases.get_historical_data.get_historical_data_input_data import (
    GetHistoricalDataInputData,
)
from backend.app.use_cases.get_historical_data.get_historical_data_output_data import (
    GetHistoricalDataOutputData,
)
from backend.app.use_cases.get_live_quote.get_live_quote_input_boundary import (
    GetLiveQuoteInputBoundary,
)
from backend.app.use_cases.get_live_quote.get_live_quote_input_data import (
    GetLiveQuoteInputData,
)
from backend.app.use_cases.get_live_quote.get_live_quote_output_data import (
    GetLiveQuoteOutputData,
)
from backend.app.use_cases.search_securities.search_securities_input_boundary import (
    SearchSecuritiesInputBoundary,
)
from backend.app.use_cases.search_securities.search_securities_input_data import (
    SearchSecuritiesInputData,
)
from backend.app.use_cases.search_securities.search_securities_output_data import (
    SearchSecuritiesOutputData,
)


class MarketDataController:
    """
    Clean entry point for REST routes and Python strategy plugins.
    Depends only on use-case input boundaries and presenters.
    """

    def __init__(
        self,
        historical_interactor: GetHistoricalDataInputBoundary,
        historical_presenter: GetHistoricalDataPresenter,
        live_quote_interactor: GetLiveQuoteInputBoundary,
        live_quote_presenter: GetLiveQuotePresenter,
        search_interactor: SearchSecuritiesInputBoundary,
        search_presenter: SearchSecuritiesPresenter,
    ) -> None:
        self._historical_interactor = historical_interactor
        self._historical_presenter = historical_presenter
        self._live_quote_interactor = live_quote_interactor
        self._live_quote_presenter = live_quote_presenter
        self._search_interactor = search_interactor
        self._search_presenter = search_presenter

    def get_historical_data(
        self,
        symbol: str,
        timeframe: Timeframe | str = Timeframe.D1,
        start_time: Optional[Time] = None,
        end_time: Optional[Time] = None,
        limit: Optional[int] = None,
        refresh_from_provider: bool = False,
    ) -> GetHistoricalDataOutputData:
        tf = timeframe if isinstance(timeframe, Timeframe) else Timeframe.from_str(timeframe)
        self._historical_interactor.execute(
            GetHistoricalDataInputData(
                symbol=symbol,
                timeframe=tf,
                start_time=start_time,
                end_time=end_time,
                limit=limit,
                refresh_from_provider=refresh_from_provider,
            )
        )
        assert self._historical_presenter.last_output is not None
        return self._historical_presenter.last_output

    def get_live_quote(self, symbol: str, use_cached: bool = False) -> GetLiveQuoteOutputData:
        self._live_quote_interactor.execute(GetLiveQuoteInputData(symbol=symbol, use_cached=use_cached))
        assert self._live_quote_presenter.last_output is not None
        return self._live_quote_presenter.last_output

    def search_securities(
        self,
        query: str,
        asset_class: Optional[str] = None,
        limit: int = 20,
        refresh_from_provider: bool = False,
    ) -> SearchSecuritiesOutputData:
        self._search_interactor.execute(
            SearchSecuritiesInputData(
                query=query,
                asset_class=asset_class,
                limit=limit,
                refresh_from_provider=refresh_from_provider,
            )
        )
        assert self._search_presenter.last_output is not None
        return self._search_presenter.last_output
