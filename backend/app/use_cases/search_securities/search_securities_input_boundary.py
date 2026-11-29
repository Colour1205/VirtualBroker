from .search_securities_input_data import SearchSecuritiesInputData


class SearchSecuritiesInputBoundary:
    def execute(self, request: SearchSecuritiesInputData) -> None:
        raise NotImplementedError
