from dataclasses import dataclass


@dataclass(frozen=True)
class GetOrderDetailsInputData:
    user_id: str
    order_id: str
