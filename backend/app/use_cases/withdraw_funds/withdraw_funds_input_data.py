from dataclasses import dataclass

from backend.app.domain.value_objects.money import Money


@dataclass(frozen=True)
class WithdrawFundsInputData:
    user_id: str
    amount: Money
    request_id: str | None = None
