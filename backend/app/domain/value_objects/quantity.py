from __future__ import annotations

from decimal import Decimal
from typing import Union

Number = Union[int, float, Decimal, str]


class Quantity:
    def __init__(self, amount: Number):
        self._amount = Decimal(str(amount))

    def value(self) -> float:
        """Return numeric quantity as float without integer truncation."""
        return float(self._amount)

    def to_decimal(self) -> Decimal:
        """Return exact Decimal quantity."""
        return self._amount

    def _to_decimal(self, other: Union[Quantity, Number]) -> Decimal:
        if isinstance(other, Quantity):
            return other._amount
        return Decimal(str(other))

    def __add__(self, other: Union[Quantity, Number]) -> Quantity:
        return Quantity(self._amount + self._to_decimal(other))

    def __radd__(self, other: Number) -> Quantity:
        return self + other

    def __sub__(self, other: Union[Quantity, Number]) -> Quantity:
        return Quantity(self._amount - self._to_decimal(other))

    def __rsub__(self, other: Number) -> Quantity:
        return Quantity(self._to_decimal(other) - self._amount)

    def __mul__(self, other: object):
        if hasattr(other, "to_decimal") and other.__class__.__name__ == "Money":
            return other * self._amount
        return Quantity(self._amount * Decimal(str(other)))

    def __rmul__(self, other: object):
        return self * other

    def __truediv__(self, other: Number) -> Quantity:
        return Quantity(self._amount / Decimal(str(other)))

    def __abs__(self) -> Quantity:
        return Quantity(abs(self._amount))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, (Quantity, int, float, Decimal)):
            return self._amount == self._to_decimal(other)
        return False

    def __lt__(self, other: Union[Quantity, Number]) -> bool:
        return self._amount < self._to_decimal(other)

    def __le__(self, other: Union[Quantity, Number]) -> bool:
        return self._amount <= self._to_decimal(other)

    def __gt__(self, other: Union[Quantity, Number]) -> bool:
        return self._amount > self._to_decimal(other)

    def __ge__(self, other: Union[Quantity, Number]) -> bool:
        return self._amount >= self._to_decimal(other)

    def __str__(self) -> str:
        return f"{self.value():.4f}".rstrip("0").rstrip(".")

    def __repr__(self) -> str:
        return f"Quantity({self._amount})"
