"""When to remind about something that runs out, and whom."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from zoneinfo import ZoneInfo


class Audience(StrEnum):
    OWNER = "owner"
    OWNER_AND_DEPUTY = "owner_and_deputy"
    EVERYONE_CONCERNED = "everyone_concerned"  # the pair and the desk's channel


@dataclass(frozen=True, slots=True)
class Reminder:
    rung: int
    audience: Audience


@dataclass(frozen=True, slots=True)
class Ladder:
    """Days before the end at which somebody hears about it, and more people as it gets closer."""

    rungs: tuple[int, ...]
    deputy_from: int
    everyone_from: int

    def __post_init__(self) -> None:
        if not self.rungs or list(self.rungs) != sorted(set(self.rungs), reverse=True):
            raise ValueError("reminder days go from the earliest to the latest, without repeats")
        if self.rungs[-1] < 0:
            raise ValueError("a reminder after the end is too late to be one")
        if self.everyone_from > self.deputy_from:
            raise ValueError("the deputy hears about it before everyone does")

    def next_reminder(self, days_left: int, sent: Collection[int]) -> Reminder | None:
        """The reminder due now, if any.

        Only the closest rung counts: something first noticed five days before its end gets one
        reminder, not one for every rung that has already passed.
        """
        reached = [rung for rung in self.rungs if days_left <= rung]
        if not reached or min(reached) in sent:
            return None
        rung = min(reached)
        if rung <= self.everyone_from:
            return Reminder(rung, Audience.EVERYONE_CONCERNED)
        if rung <= self.deputy_from:
            return Reminder(rung, Audience.OWNER_AND_DEPUTY)
        return Reminder(rung, Audience.OWNER)


def days_left(ends_at: datetime, now: datetime, zone: ZoneInfo) -> int:
    """Calendar days in the company's time zone; negative once the day has passed."""
    return (ends_at.astimezone(zone).date() - now.astimezone(zone).date()).days
