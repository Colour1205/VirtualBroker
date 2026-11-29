from dataclasses import dataclass


@dataclass(frozen=True)
class ExecuteOrderInputData:
    user_id: str
    order_id: str
