from __future__ import annotations

from typing import Optional

from backend.app.use_cases.get_historical_data.get_historical_data_output_boundary import (
    GetHistoricalDataOutputBoundary,
)
from backend.app.use_cases.get_historical_data.get_historical_data_output_data import (
    GetHistoricalDataOutputData,
)
from backend.app.use_cases.get_live_quote.get_live_quote_output_boundary import (
    GetLiveQuoteOutputBoundary,
)
from backend.app.use_cases.get_live_quote.get_live_quote_output_data import (
    GetLiveQuoteOutputData,
)
from backend.app.use_cases.search_securities.search_securities_output_boundary import (
    SearchSecuritiesOutputBoundary,
)
from backend.app.use_cases.search_securities.search_securities_output_data import (
    SearchSecuritiesOutputData,
)


class GetHistoricalDataPresenter(GetHistoricalDataOutputBoundary):
    def __init__(self) -> None:
        self.last_output: Optional[GetHistoricalDataOutputData] = None

    def present(self, output_data: GetHistoricalDataOutputData) -> None:
        self.last_output = output_data


class GetLiveQuotePresenter(GetLiveQuoteOutputBoundary):
    def __init__(self) -> None:
        self.last_output: Optional[GetLiveQuoteOutputData] = None

    def present(self, output_data: GetLiveQuoteOutputData) -> None:
        self.last_output = output_data


class SearchSecuritiesPresenter(SearchSecuritiesOutputBoundary):
    def __init__(self) -> None:
        self.last_output: Optional[SearchSecuritiesOutputData] = None

    def present(self, output_data: SearchSecuritiesOutputData) -> None:
        self.last_output = output_data
