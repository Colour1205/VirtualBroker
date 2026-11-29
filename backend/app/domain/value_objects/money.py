from __future__ import annotations

from decimal import Decimal, ROUND_DOWN
from typing import Union

Number = Union[int, float, Decimal, str]


class Money:
    def __init__(self, amount: Number):
        self._amount = Decimal(str(amount))

    def amount(self) -> float:
        """Return the amount rounded down to 2 decimal places for display."""
        return float(self._amount.quantize(Decimal("0.01"), rounding=ROUND_DOWN))

    def to_decimal(self) -> Decimal:
        """Return the full-precision Decimal representation."""
        return self._amount

    def _to_decimal(self, other: Union[Money, Number]) -> Decimal:
        if isinstance(other, Money):
            return other._amount
        return Decimal(str(other))

    def __add__(self, other: Union[Money, Number]) -> Money:
        return Money(self._amount + self._to_decimal(other))

    def __radd__(self, other: Number) -> Money:
        return self + other

    def __sub__(self, other: Union[Money, Number]) -> Money:
        return Money(self._amount - self._to_decimal(other))

    def __rsub__(self, other: Number) -> Money:
        return Money(self._to_decimal(other) - self._amount)

    def __mul__(self, other: object) -> Money:
        if hasattr(other, "to_decimal"):
            factor = other.to_decimal()
        else:
            factor = Decimal(str(other))
        return Money(self._amount * factor)

    def __rmul__(self, other: object) -> Money:
        return self * other

    def __truediv__(self, other: object) -> Money:
        """Divide Money by a number or Quantity. Returns Money per unit."""
        if hasattr(other, "to_decimal"):
            divisor = other.to_decimal()
        elif hasattr(other, "value"):
            divisor = Decimal(str(other.value()))
        else:
            divisor = Decimal(str(other))
        return Money(self._amount / divisor)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (Money, int, float, Decimal)):
            return self._amount == self._to_decimal(other)
        return False

    def __lt__(self, other: Union[Money, Number]) -> bool:
        return self._amount < self._to_decimal(other)

    def __le__(self, other: Union[Money, Number]) -> bool:
        return self._amount <= self._to_decimal(other)

    def __gt__(self, other: Union[Money, Number]) -> bool:
        return self._amount > self._to_decimal(other)

    def __ge__(self, other: Union[Money, Number]) -> bool:
        return self._amount >= self._to_decimal(other)

    def __bool__(self) -> bool:
        return self._amount != Decimal("0")

    def __str__(self) -> str:
        return f"{self.amount():.2f}"

    def __repr__(self) -> str:
        return f"Money({str(self._amount)})"

    def __neg__(self) -> Money:
        return Money(-self._amount)
