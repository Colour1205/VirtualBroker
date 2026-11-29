from backend.app.domain.portfolio import Portfolio
from backend.app.domain.value_objects.id import Id
from backend.app.domain.value_objects.money import Money


class User:
    """User entity holding identity, portfolio, and cash balance."""

    def __init__(self, user_id: str | None = None, balance: Money | int | float = 0):
        self.user_id = user_id or Id.generate()
        self.portfolio = Portfolio()
        self.balance = balance if isinstance(balance, Money) else Money(balance)
