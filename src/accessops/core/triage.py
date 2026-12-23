"""What the first line does with an alert: how fast it answers and when it passes it on."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from accessops.core.worktime import WorkWeek


class Severity(StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class Answer:
    respond_by: datetime
    wake_on_call: bool


def triage(
    severity: Severity,
    opened_at: datetime,
    week: WorkWeek,
    promises: Mapping[Severity, timedelta],
) -> Answer:
    """A critical alert outside working hours goes straight to the on-call engineer.

    Everything else waits for the first line, and its time counts in working hours.
    """
    if severity is Severity.CRITICAL and not week.is_open(opened_at):
        return Answer(opened_at + promises[severity], wake_on_call=True)
    return Answer(week.add(opened_at, promises[severity]), wake_on_call=False)
