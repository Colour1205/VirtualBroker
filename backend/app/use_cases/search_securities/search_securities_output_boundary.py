from .search_securities_output_data import SearchSecuritiesOutputData


class SearchSecuritiesOutputBoundary:
    def present(self, output_data: SearchSecuritiesOutputData) -> None:
        raise NotImplementedError
