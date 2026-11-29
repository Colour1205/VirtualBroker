from .get_live_quote_input_data import GetLiveQuoteInputData


class GetLiveQuoteInputBoundary:
    def execute(self, request: GetLiveQuoteInputData) -> None:
        raise NotImplementedError
