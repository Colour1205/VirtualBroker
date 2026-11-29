from .get_historical_data_input_data import GetHistoricalDataInputData


class GetHistoricalDataInputBoundary:
    def execute(self, request: GetHistoricalDataInputData) -> None:
        raise NotImplementedError
