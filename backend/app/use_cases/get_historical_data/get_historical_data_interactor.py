from __future__ import annotations

from backend.app.domain.Exceptions import MarketDataUnavailableError

from .get_historical_data_data_access_interface import GetHistoricalDataDataAccessInterface
from .get_historical_data_input_boundary import GetHistoricalDataInputBoundary
from .get_historical_data_input_data import GetHistoricalDataInputData
from .get_historical_data_output_boundary import GetHistoricalDataOutputBoundary
from .get_historical_data_output_data import GetHistoricalDataOutputData


class GetHistoricalDataInteractor(GetHistoricalDataInputBoundary):
    """Read-through interactor: checks NoSQL store first, backfills from provider on miss."""

    def __init__(
        self,
        presenter: GetHistoricalDataOutputBoundary,
        data_access: GetHistoricalDataDataAccessInterface,
    ):
        self.presenter = presenter
        self.data_access = data_access

    def execute(self, request: GetHistoricalDataInputData) -> None:
        symbol = request.symbol.strip().upper()
        if not symbol:
            self.presenter.present(
                GetHistoricalDataOutputData(
                    symbol="",
                    timeframe=request.timeframe,
                    bars=[],
                    from_cache=False,
                    success=False,
                    message="Symbol cannot be empty",
                )
            )
            return

        if not request.refresh_from_provider:
            stored = self.data_access.get_stored_bars(
                symbol=symbol,
                timeframe=request.timeframe,
                start_time=request.start_time,
                end_time=request.end_time,
                limit=request.limit,
            )
            if stored:
                self.presenter.present(
                    GetHistoricalDataOutputData(
                        symbol=symbol,
                        timeframe=request.timeframe,
                        bars=stored,
                        from_cache=True,
                        success=True,
                    )
                )
                return

        try:
            fetched = self.data_access.fetch_bars_from_provider(
                symbol=symbol,
                timeframe=request.timeframe,
                start_time=request.start_time,
                end_time=request.end_time,
                limit=request.limit,
            )
        except MarketDataUnavailableError as exc:
            self.presenter.present(
                GetHistoricalDataOutputData(
                    symbol=symbol,
                    timeframe=request.timeframe,
                    bars=[],
                    from_cache=False,
                    success=False,
                    message=str(exc),
                )
            )
            return

        if fetched:
            self.data_access.save_bars(fetched)

        self.presenter.present(
            GetHistoricalDataOutputData(
                symbol=symbol,
                timeframe=request.timeframe,
                bars=fetched,
                from_cache=False,
                success=bool(fetched),
                message="" if fetched else f"No historical bars found for {symbol}",
            )
        )
