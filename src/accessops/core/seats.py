"""What a service costs, and how much of it nobody uses."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from accessops.core.access import Account
from accessops.core.money import Money


@dataclass(frozen=True, slots=True)
class Plan:
    price: Money
    months: int  # what the price covers: 1 for monthly billing, 12 for yearly
    seats: int | None  # None: one price for everybody

    def monthly(self) -> Money:
        whole = self.price if self.seats is None else self.price.times(self.seats)
        return whole.per_month(self.months)

    def monthly_for(self, seats: int) -> Money:
        """What `seats` seats cost. With one price for everybody, giving some up saves nothing."""
        if self.seats is None:
            return Money(self.price.amount * 0, self.price.currency)
        return self.price.times(seats).per_month(self.months)


@dataclass(frozen=True, slots=True)
class SeatAudit:
    used: int
    free: int
    over: int  # accounts beyond what is paid for
    idle: tuple[Account, ...]
    monthly: Money
    saving: Money  # per month, if the free and the idle seats go


def is_idle(
    account: Account, known_since: datetime | None, now: datetime, idle_after: timedelta
) -> bool:
    """Nobody signed in for `idle_after`.

    An account that never signed in counts from the day the desk first saw it, so a colleague
    who starts tomorrow is not idle today.
    """
    if not account.active:
        return False
    since = account.last_seen or known_since
    return since is not None and now - since >= idle_after


def audit(plan: Plan, active: Collection[Account], idle: Collection[Account]) -> SeatAudit:
    used = len(active)
    bought = used if plan.seats is None else plan.seats
    free = max(bought - used, 0)
    return SeatAudit(
        used=used,
        free=free,
        over=max(used - bought, 0),
        idle=tuple(idle),
        monthly=plan.monthly(),
        saving=plan.monthly_for(free + len(idle)),
    )
