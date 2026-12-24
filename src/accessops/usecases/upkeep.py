"""What runs out and what it costs: subscriptions, domains, certificates, seats."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db import transaction

from accessops.company import Company, Service
from accessops.core.access import Account
from accessops.core.deadlines import Audience, days_left
from accessops.core.money import Money
from accessops.core.seats import Plan, SeatAudit, audit, is_idle
from accessops.ports import CertificateProbe, DomainLookup, OutsideError
from accessops.registers.models import (
    Deadline,
    DeadlineKind,
    Finding,
    KnownAccount,
    SeatCount,
    SentReminder,
)
from accessops.usecases import findings
from accessops.usecases.base import (
    DESK_CHANNEL,
    Actor,
    need_operator,
    record,
    tell_all,
)

# --- things that run out


@dataclass(frozen=True, slots=True)
class _Look:
    """One look at one thing: its end date, or why it could not be read."""

    kind: DeadlineKind
    subject: str
    owner: str
    deputy: str
    ends_at: datetime | None
    problem: str = ""
    service: str = ""
    renews_itself: bool = False


def collect_deadlines(
    actor: Actor,
    company: Company,
    certificates: CertificateProbe,
    domains: DomainLookup,
    now: datetime,
) -> list[Deadline]:
    """Read every end date anew: from the register, from the server itself, from the registry."""
    need_operator(actor)
    looks = [
        *_subscriptions(company),
        *_certificates(company, certificates),
        *_domains(company, domains),
    ]
    with transaction.atomic():
        known = {(one.kind, one.subject): one for one in Deadline.objects.select_for_update()}
        for look in looks:
            deadline = known.pop((look.kind.value, look.subject), None) or Deadline(
                kind=look.kind, subject=look.subject
            )
            deadline.service = look.service
            deadline.owner = look.owner
            deadline.deputy = look.deputy
            deadline.renews_itself = look.renews_itself
            deadline.problem = look.problem
            deadline.checked_at = now
            # A failed look does not erase the date that is known.
            deadline.ends_at = look.ends_at or deadline.ends_at
            deadline.save()
        for gone in known.values():
            gone.delete()
    return list(Deadline.objects.all())


def _subscriptions(company: Company) -> Iterator[_Look]:
    for service in company.services:
        if service.contract:
            ends = datetime.combine(
                service.contract.renews_on, time.min, tzinfo=company.about.timezone
            )
            yield _Look(
                Deadline.Kind.SUBSCRIPTION, service.name, service.owner, service.deputy, ends,
                service=service.id, renews_itself=service.contract.renews_itself,
            )  # fmt: skip


def _certificates(company: Company, probe: CertificateProbe) -> Iterator[_Look]:
    for one in company.watched.certificates:
        try:
            facts = probe.read(one.host, one.port)
        except OutsideError as error:
            ends, problem = None, str(error)
        else:
            ends, problem = facts.ends_at, facts.problem
        # The web servers renew them, so a reminder means that a renewal has not happened.
        yield _Look(
            Deadline.Kind.CERTIFICATE, one.host, one.owner, one.deputy, ends, problem,
            renews_itself=True,
        )  # fmt: skip


def _domains(company: Company, lookup: DomainLookup) -> Iterator[_Look]:
    for one in company.watched.domains:
        ends, problem = None, ""
        try:
            ends = lookup.ends_at(one.name)
        except OutsideError as error:
            problem = str(error)
        yield _Look(Deadline.Kind.DOMAIN, one.name, one.owner, one.deputy, ends, problem)


@transaction.atomic
def remind(actor: Actor, company: Company, now: datetime) -> int:
    """Send the reminders that are due today, each one once."""
    need_operator(actor)
    sent = 0
    for deadline in Deadline.objects.select_for_update().filter(ends_at__isnull=False):
        assert deadline.ends_at is not None  # noqa: S101 - the filter above
        already = set(
            deadline.reminders.filter(ends_at=deadline.ends_at).values_list("rung", flat=True)
        )
        left = days_left(deadline.ends_at, now, company.about.timezone)
        reminder = company.policy.reminders.ladder.next_reminder(left, already)
        if reminder is None:
            continue
        SentReminder.objects.create(
            deadline=deadline, ends_at=deadline.ends_at, rung=reminder.rung, sent_at=now
        )
        audience = {deadline.owner}
        if reminder.audience is not Audience.OWNER:
            audience.add(deadline.deputy)
        if reminder.audience is Audience.EVERYONE_CONCERNED:
            audience.add(DESK_CHANNEL)
        tell_all(audience, _reminder_text(deadline, left, company), now)
        record(
            actor, "reminder.sent", deadline.subject, now,
            kind=deadline.kind, days_left=left, to=sorted(audience),
        )  # fmt: skip
        sent += 1
    return sent


def _reminder_text(deadline: Deadline, left: int, company: Company) -> str:
    assert deadline.ends_at is not None  # noqa: S101 - the caller filters
    day = deadline.ends_at.astimezone(company.about.timezone).strftime("%d.%m.%Y")
    when = f"через {left} дн., {day}" if left > 0 else "сьогодні" if left == 0 else f"ще {day}"
    what = f"{Deadline.Kind(deadline.kind).label.capitalize()} «{deadline.subject}»"
    if deadline.kind == Deadline.Kind.SUBSCRIPTION and deadline.renews_itself:
        advice = "Продовжиться сама: перевірте, чи вона ще потрібна і чи чинна картка."
    elif deadline.kind == Deadline.Kind.CERTIFICATE:
        advice = "Мав оновитися сам. Перевірте, чому цього не сталося."
    else:
        advice = "Потрібно продовжити."
    return f"{what} закінчується {when}. {advice}"


# --- seats


def audit_seats(actor: Actor, company: Company, now: datetime) -> list[SeatCount]:
    """Count who uses what we pay for, in one currency."""
    need_operator(actor)
    counts: list[SeatCount] = []
    over = []
    for service in company.services:
        if service.plan is None:
            continue
        result = seat_audit(company, service, now)
        counts.append(_count(company, service, service.plan.terms, result, now))
        if result is None:
            continue
        if result.over:
            text = f"«{service.name}»: {result.used} людей на {service.plan.seats} місць."
            over.append(findings.Seen(Finding.Kind.SEATS_OVER, service.id, service.id, text))
        if result.idle:
            names = ", ".join(sorted(account.login for account in result.idle))
            text = f"«{service.name}»: давно не заходили {names}. Чи потрібен їм доступ?"
            tell_all({service.owner}, text, now)
    with transaction.atomic():
        SeatCount.objects.bulk_create(counts)
        findings.sync({Finding.Kind.SEATS_OVER}, None, over, now)
        record(actor, "seats.audited", "licences", now, services=len(counts))
    return counts


def _count(
    company: Company, service: Service, plan: Plan, result: SeatAudit | None, now: datetime
) -> SeatCount:
    currency, rates = company.about.currency, company.about.rates
    saving = result.saving if result else Money(Decimal(), plan.price.currency)
    return SeatCount(
        service=service.id,
        counted_at=now,
        bought=plan.seats,
        used=result.used if result else None,
        idle=len(result.idle) if result else 0,
        monthly=plan.monthly().to(currency, rates).amount,
        saving=saving.to(currency, rates).amount,
        currency=currency,
    )


def seat_audit(company: Company, service: Service, now: datetime) -> SeatAudit | None:
    """Who has a seat, or None while nobody has seen the service's own user list.

    What people said they did by hand is not that list: seats that look free may be taken.
    """
    assert service.plan is not None  # noqa: S101 - callers filter
    listed = list(KnownAccount.objects.filter(service=service.id))
    if not any(one.confirmed for one in listed):
        return None
    robots = {robot.login for robot in service.robots}
    known = [one for one in listed if one.active and one.login not in robots]
    accounts = {
        one.external_id: Account(
            one.external_id, one.login, one.email, one.role or None, one.active, one.last_seen
        )
        for one in known
    }
    idle_after = timedelta(days=company.policy.idle_after_days)
    idle = [
        accounts[one.external_id]
        for one in known
        # A list exported without sign-in times says nothing about who is idle.
        if (one.last_seen or not service.by_hand)
        and is_idle(accounts[one.external_id], one.first_seen_at, now, idle_after)
    ]
    return audit(service.plan.terms, list(accounts.values()), idle)


def total(counts: list[SeatCount], company: Company) -> tuple[Money, Money]:
    monthly = saving = Money(Decimal(), company.about.currency)
    for count in counts:
        monthly += Money(count.monthly, count.currency)
        saving += Money(count.saving, count.currency)
    return monthly, saving
