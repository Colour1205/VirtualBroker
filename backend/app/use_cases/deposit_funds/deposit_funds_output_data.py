from dataclasses import dataclass

from backend.app.domain.value_objects.money import Money


@dataclass(frozen=True)
class DepositFundsOutputData:
    balance: Money
