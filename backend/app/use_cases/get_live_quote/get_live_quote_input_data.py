from dataclasses import dataclass


@dataclass(frozen=True)
class GetLiveQuoteInputData:
    """Input data for retrieving a live or latest cached quote."""

    symbol: str
    use_cached: bool = False
