"""When a regular duty is due.

A duty is described by its latest slot: the last moment, now or earlier, at which it should have
started. After a stoppage only that one is due, not every slot that was missed.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol, runtime_checkable

from accessops.core.worktime import WorkWeek

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_EVERY = re.compile(r"every (\d{1,4}) min")
_AT = re.compile(r"(daily|workdays|quarter|mon|tue|wed|thu|fri|sat|sun|day (\d{1,2})) (\d\d:\d\d)")


@runtime_checkable
class Timetable(Protocol):
    @property
    def text(self) -> str: ...  # as the register says it

    def latest_slot(self, now: datetime, week: WorkWeek) -> datetime: ...


@dataclass(frozen=True, slots=True)
class Every:
    text: str
    interval: timedelta

    def latest_slot(self, now: datetime, week: WorkWeek) -> datetime:
        return now - (now - datetime(2026, 1, 1, tzinfo=UTC)) % self.interval


@dataclass(frozen=True, slots=True)
class AtTime:
    text: str
    at: time
    falls_on: Callable[[date, WorkWeek], bool]

    def latest_slot(self, now: datetime, week: WorkWeek) -> datetime:
        day = now.astimezone(week.zone).date()
        # The longest gap is a quarter; a year more than covers any run of days off.
        for back in range(366):
            candidate = day - timedelta(days=back)
            slot = datetime.combine(candidate, self.at, tzinfo=week.zone).astimezone(UTC)
            if slot <= now and self.falls_on(candidate, week):
                return slot
        raise ValueError(f"'{self.text}' has not come up once in a year")


def parse(text: str) -> Timetable:
    """Read `every 15 min`, `daily 02:00`, `workdays 09:05`, `mon 10:00`, `day 1 10:00` or
    `quarter 10:00` (the first working day of a quarter)."""
    if match := _EVERY.fullmatch(text):
        minutes = int(match[1])
        if not 1 <= minutes <= 24 * 60:
            raise ValueError(f"'{text}': minutes must be from 1 to 1440")
        return Every(text, timedelta(minutes=minutes))
    match = _AT.fullmatch(text)
    if not match:
        raise ValueError(f"'{text}' is not a timetable")
    try:
        at = time.fromisoformat(match[3])
    except ValueError as error:
        raise ValueError(f"'{text}': {match[3]} is not a time of day") from error
    return AtTime(text, at, _day_rule(text, match[1], match[2]))


def _day_rule(text: str, when: str, day_of_month: str | None) -> Callable[[date, WorkWeek], bool]:
    if day_of_month:
        number = int(day_of_month)
        if not 1 <= number <= 28:
            raise ValueError(f"'{text}': a day from 1 to 28, which every month has")
        return lambda day, week: day.day == number
    if when in WEEKDAYS:
        weekday = WEEKDAYS.index(when)
        return lambda day, week: day.weekday() == weekday
    rules: dict[str, Callable[[date, WorkWeek], bool]] = {
        "daily": lambda day, week: True,
        "workdays": lambda day, week: week.is_workday(day),
        "quarter": _first_workday_of_quarter,
    }
    return rules[when]


def _first_workday_of_quarter(day: date, week: WorkWeek) -> bool:
    if day.month % 3 != 1 or not week.is_workday(day):
        return False
    return not any(week.is_workday(day.replace(day=earlier)) for earlier in range(1, day.day))
