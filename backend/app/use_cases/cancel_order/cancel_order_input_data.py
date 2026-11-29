from dataclasses import dataclass


@dataclass(frozen=True)
class CancelOrderInputData:
    symbol: str
    user_id: str
    order_id: str
    reason: str = ""
