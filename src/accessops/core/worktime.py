"""Working hours in the company's own time zone.

Answers are promised in working time: a request that arrives on Friday evening is not late on
Saturday morning.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True, slots=True)
class WorkWeek:
    zone: ZoneInfo
    days: frozenset[int]  # Monday is 0
    opens: time
    closes: time
    days_off: frozenset[date] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.days or not self.days <= set(range(7)):
            raise ValueError("working days are numbers from 0 (Monday) to 6, at least one")
        if self.opens >= self.closes:
            raise ValueError("the working day must open before it closes")

    def is_workday(self, day: date) -> bool:
        return day.weekday() in self.days and day not in self.days_off

    def is_open(self, moment: datetime) -> bool:
        local = moment.astimezone(self.zone)
        return self.is_workday(local.date()) and self.opens <= local.time() < self.closes

    def add(self, moment: datetime, working: timedelta) -> datetime:
        """The moment when `working` time has passed, counting only open hours."""
        if working < timedelta(0):
            raise ValueError("working time cannot be negative")
        left = working
        for opens, closes in self._shifts(moment):
            start = max(opens, moment)
            if left <= closes - start:
                return start + left
            left -= closes - start
        raise AssertionError("unreachable: shifts never end")

    def end_of_day(self, moment: datetime, days: int) -> datetime:
        """Closing time on the `days`-th working day after the day of `moment`."""
        if days < 1:
            raise ValueError("count at least one working day")
        day = moment.astimezone(self.zone).date()
        while days:
            day += timedelta(days=1)
            days -= self.is_workday(day)
        return self._utc(day, self.closes)

    def workday_before(self, day: date, count: int) -> date:
        """The `count`-th working day before `day`; `day` itself for 0."""
        while count > 0:
            day -= timedelta(days=1)
            count -= self.is_workday(day)
        return day

    def opening(self, day: date) -> datetime:
        """When the office opens on `day`, or would open on a day off."""
        return self._utc(day, self.opens)

    def between(self, start: datetime, end: datetime) -> timedelta:
        """How much working time lies between two moments."""
        total = timedelta(0)
        if end <= start:
            return total
        for opens, closes in self._shifts(start):
            if opens >= end:
                break
            total += min(closes, end) - max(opens, start)
        return total

    def _shifts(self, moment: datetime) -> Iterator[tuple[datetime, datetime]]:
        """Open hours in UTC, from the shift that is still open at `moment` onwards."""
        day = moment.astimezone(self.zone).date()
        while True:
            if self.is_workday(day):
                closes = self._utc(day, self.closes)
                if closes > moment:
                    yield self._utc(day, self.opens), closes
            day += timedelta(days=1)

    def _utc(self, day: date, at: time) -> datetime:
        return datetime.combine(day, at, tzinfo=self.zone).astimezone(UTC)
