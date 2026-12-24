"""When a credential has to be replaced, and who still knows the current one."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class Why(StrEnum):
    NEVER = "never_rotated"
    AGE = "too_old"
    SOMEONE_LEFT = "someone_left"


@dataclass(frozen=True, slots=True)
class Held:
    """One person's time with a role that opens the credential."""

    login: str
    since: datetime
    until: datetime | None  # None: still has it


@dataclass(frozen=True, slots=True)
class RotationDue:
    why: Why
    since: datetime | None  # when it became due; None when it never was rotated
    who: tuple[str, ...] = ()


def who_knows(history: Iterable[Held], now: datetime) -> set[str]:
    """Logins of everybody who can look at the current value."""
    return {
        one.login for one in history if one.since <= now and (one.until is None or one.until > now)
    }


def knew_it_and_lost_access(
    history: Iterable[Held], rotated_at: datetime, now: datetime
) -> dict[str, datetime]:
    """Login -> when they lost access, for everyone who saw the current value and may not now.

    The current value exists since `rotated_at`, so access that ended before that does not
    count. Somebody who lost the access and got it back is not on the list.
    """
    held = list(history)
    still = who_knows(held, now)
    lost: dict[str, datetime] = {}
    for one in held:
        if one.login in still or one.until is None or one.until <= rotated_at:
            continue
        lost[one.login] = max(lost.get(one.login, one.until), one.until)
    return lost


def rotation_due(
    *,
    rotated_at: datetime | None,
    max_age: timedelta,
    history: Iterable[Held],
    now: datetime,
) -> RotationDue | None:
    if rotated_at is None:
        return RotationDue(Why.NEVER, None)
    lost = knew_it_and_lost_access(history, rotated_at, now)
    if lost:
        return RotationDue(Why.SOMEONE_LEFT, min(lost.values()), tuple(sorted(lost)))
    if now - rotated_at >= max_age:
        return RotationDue(Why.AGE, rotated_at + max_age)
    return None
