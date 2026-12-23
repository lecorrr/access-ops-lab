"""Things that a check noticed and a person has to settle."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction

from accessops.company import Company
from accessops.registers.models import Finding, FindingKind, Person
from accessops.usecases.base import (
    DESK_CHANNEL,
    RUNNER,
    Actor,
    DeskError,
    NotFound,
    need_operator,
    record,
    tell,
)


@dataclass(frozen=True, slots=True)
class Seen:
    kind: FindingKind
    service: str
    subject: str
    detail: str
    login: str | None = None


@transaction.atomic
def sync(
    kinds: Collection[FindingKind], service: str | None, seen: Collection[Seen], now: datetime
) -> int:
    """Make the open findings of these kinds equal to what a check has just seen.

    What is gone closes by itself, what is new opens, and what was accepted opens again when its
    date has passed. Returns how many need a person now.
    """
    known = Finding.objects.select_for_update().filter(kind__in=kinds).exclude(status="closed")
    if service is not None:
        known = known.filter(service=service)
    present = {(one.kind, one.service, one.subject): one for one in known}
    current = {(one.kind.value, one.service, one.subject): one for one in seen}
    people = {
        person.login: person
        for person in Person.objects.filter(login__in={one.login for one in seen if one.login})
    }
    waiting = 0
    for key, one in current.items():
        finding = present.get(key)
        if finding is None:
            finding = Finding(
                kind=one.kind, service=one.service, subject=one.subject, opened_at=now
            )
            tell(DESK_CHANNEL, f"Знахідка: {one.detail}", now)
            record(RUNNER, "finding.opened", one.subject, now, kind=one.kind, service=one.service)
        elif finding.accepted_until and finding.accepted_until <= now:
            finding.status = Finding.Status.OPEN
            finding.accepted_until = None
            record(RUNNER, "finding.reopened", one.subject, now, kind=one.kind)
        finding.detail = one.detail
        finding.person = people.get(one.login or "")
        finding.seen_at = now
        finding.save()
        waiting += finding.status == Finding.Status.OPEN
    for key, finding in present.items():
        if key not in current:
            _close(finding, finding.comment or "зникло", now)
            record(RUNNER, "finding.gone", finding.subject, now, kind=finding.kind)
    return waiting


def _close(finding: Finding, comment: str, now: datetime) -> None:
    finding.status = Finding.Status.CLOSED
    finding.closed_at = now
    finding.comment = comment
    finding.save(update_fields=["status", "closed_at", "comment", "decided_by"])


def open_one(finding_id: int) -> Finding:
    finding = Finding.objects.filter(pk=finding_id).exclude(status="closed").first()
    if finding is None:
        raise NotFound("Такої відкритої знахідки немає.")
    return finding


@transaction.atomic
def close(actor: Actor, finding: Finding, comment: str, now: datetime) -> Finding:
    finding.decided_by = actor.login
    _close(finding, comment, now)
    record(actor, "finding.closed", finding.subject, now, kind=finding.kind, comment=comment)
    return finding


@transaction.atomic
def accept(actor: Actor, company: Company, finding_id: int, comment: str, now: datetime) -> Finding:
    """Leave things as they are until a date, with a name and a reason."""
    need_operator(actor)
    finding = open_one(finding_id)
    if not comment.strip():
        raise DeskError("Напишіть, чому це можна лишити як є.")
    finding.status = Finding.Status.ACCEPTED
    finding.accepted_until = now + timedelta(days=company.policy.accept_findings_for_days)
    finding.decided_by = actor.login
    finding.comment = comment.strip()
    finding.save(update_fields=["status", "accepted_until", "decided_by", "comment"])
    record(actor, "finding.accepted", finding.subject, now, kind=finding.kind, comment=comment)
    return finding
