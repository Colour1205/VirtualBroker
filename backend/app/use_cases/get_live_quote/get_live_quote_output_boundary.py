from .get_live_quote_output_data import GetLiveQuoteOutputData


class GetLiveQuoteOutputBoundary:
    def present(self, output_data: GetLiveQuoteOutputData) -> None:
        raise NotImplementedError
