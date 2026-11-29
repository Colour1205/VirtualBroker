from dataclasses import dataclass


@dataclass(frozen=True)
class CancelOrderOutputData:
    order_id: str
    success: bool
    message: str = ""
