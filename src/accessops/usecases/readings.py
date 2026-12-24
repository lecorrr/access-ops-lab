"""The state of the desk in numbers, for the monitoring."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Count, Min

from accessops.company import Company
from accessops.registers.models import (
    AccessRequest,
    AccessStep,
    BackupState,
    Deadline,
    Finding,
    Incident,
    Order,
    ServiceRequest,
)
from accessops.usecases import credentials, notices
from accessops.usecases.controls import Standing, standings


@dataclass(frozen=True, slots=True)
class Readings:
    controls: Sequence[Standing]
    findings: Mapping[str, int]  # kind -> how many are open
    incidents: Mapping[str, int]  # severity -> how many are open
    late_requests: int
    late_tasks: int
    credentials_due: int
    deadlines: Sequence[Deadline]
    backups: Sequence[BackupState]
    undelivered: int
    oldest_order: datetime | None


def take(company: Company, now: datetime) -> Readings:
    waiting = Order.objects.filter(status__in=[Order.Status.WAITING, Order.Status.RUNNING])
    return Readings(
        controls=standings(company, now),
        findings=dict(
            Finding.objects.filter(status=Finding.Status.OPEN)
            .order_by()
            .values_list("kind")
            .annotate(count=Count("id"))
        ),
        incidents=dict(
            Incident.objects.filter(closed_at__isnull=True)
            .order_by()
            .values_list("severity")
            .annotate(count=Count("id"))
        ),
        late_requests=sum(
            requests.filter(status="waiting", answer_by__lt=now).count()
            for requests in (AccessRequest.objects, ServiceRequest.objects)
        ),
        late_tasks=AccessStep.objects.filter(status=AccessStep.Status.OPEN, due_at__lt=now).count(),
        credentials_due=sum(state.due is not None for state in credentials.states(company, now)),
        deadlines=list(Deadline.objects.all()),
        backups=list(BackupState.objects.all()),
        undelivered=notices.undelivered(now),
        oldest_order=waiting.aggregate(oldest=Min("asked_at"))["oldest"],
    )
