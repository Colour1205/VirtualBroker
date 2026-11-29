from .get_historical_data_output_data import GetHistoricalDataOutputData


class GetHistoricalDataOutputBoundary:
    def present(self, output_data: GetHistoricalDataOutputData) -> None:
        raise NotImplementedError
