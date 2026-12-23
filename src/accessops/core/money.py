"""Exact amounts with their currency."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Money:
    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        if not self.amount.is_finite() or self.amount != self.amount.quantize(CENT):
            raise ValueError(f"{self.amount} is not an amount with two decimals")
        if len(self.currency) != 3 or not self.currency.isalpha() or not self.currency.isupper():
            raise ValueError(f"'{self.currency}' is not a currency code")

    def __str__(self) -> str:
        """As people here write it: 43 333,47 UAH, with spaces that do not break the line."""
        digits = f"{self.amount:,.2f}".replace(",", "\u00a0").replace(".", ",")
        return f"{digits}\u00a0{self.currency}"

    def __add__(self, other: Money) -> Money:
        if other.currency != self.currency:
            raise ValueError(f"cannot add {other.currency} to {self.currency}")
        return Money(self.amount + other.amount, self.currency)

    def times(self, count: int) -> Money:
        return Money(self.amount * count, self.currency)

    def per_month(self, months: int) -> Money:
        """The monthly share of a price that covers `months`."""
        return Money((self.amount / months).quantize(CENT, ROUND_HALF_UP), self.currency)

    def to(self, currency: str, rates: Mapping[str, Decimal]) -> Money:
        """Convert with rates that say how much of `currency` one unit of each other costs."""
        if self.currency == currency:
            return self
        if self.currency not in rates:
            raise ValueError(f"no accounting rate for {self.currency}")
        amount = (self.amount * rates[self.currency]).quantize(CENT, ROUND_HALF_UP)
        return Money(amount, currency)
