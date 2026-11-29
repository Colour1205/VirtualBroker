from dataclasses import dataclass


@dataclass(frozen=True)
class GetOrderHistoryInputData:
    user_id: str
