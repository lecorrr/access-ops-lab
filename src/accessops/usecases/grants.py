"""The access register: what is open, why, and until when."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime

from django.db import transaction
from django.db.models import Q

from accessops.company import Company
from accessops.core.access import Entitlement, highest_role
from accessops.registers.models import AccessRequest, Grant, Person, StandardException
from accessops.usecases.base import (
    RUNNER,
    Actor,
    DeskError,
    NotAllowed,
    NotFound,
    day_and_time,
    record,
    service_of,
    take_turns,
    tell,
)
from accessops.usecases.controls import ask_to_run


def open_grants(now: datetime) -> Q:
    return Q(closed_at__isnull=True) & (Q(expires_at__isnull=True) | Q(expires_at__gt=now))


def access_starts(company: Company, person: Person) -> datetime:
    """Accounts are ready a little before the first day.

    Counted in working days: a part of the work is done by hand, and for whoever starts on Monday
    somebody has to do it on Friday.
    """
    early = company.policy.access.open_workdays_before_start
    day = company.about.week.workday_before(person.start_date, early)
    return datetime.combine(day, datetime.min.time(), tzinfo=company.about.timezone)


@transaction.atomic
def bring_up_to_date(actor: Actor, company: Company, now: datetime) -> dict[str, int]:
    """Make the open grants follow the standards, the calendar and the list of people."""
    take_turns("grants")
    counts = {"opened": 0, "closed": 0}
    counts["closed"] += _close_expired(actor, company, now)
    held: dict[int, list[Grant]] = defaultdict(list)
    for grant in Grant.objects.select_for_update().filter(closed_at__isnull=True):
        held[grant.person_id].append(grant)
    without: dict[int, set[Entitlement]] = defaultdict(set)
    for exception in StandardException.objects.filter(closed_at__isnull=True):
        without[exception.person_id].add(Entitlement(exception.service, exception.role))

    for person in Person.objects.all():
        if person.has_left(now):
            counts["closed"] += _close_all(actor, person, held[person.pk], now)
        elif now >= access_starts(company, person):
            opened, closed = _follow_standard(
                actor, company, person, held[person.pk], without[person.pk], now
            )
            counts["opened"] += opened
            counts["closed"] += closed
    return counts


def _close_expired(actor: Actor, company: Company, now: datetime) -> int:
    expired = Grant.objects.select_for_update().filter(closed_at__isnull=True, expires_at__lte=now)
    count = 0
    for grant in expired.select_related("person"):
        count += 1
        # Access ended when it ran out, even if this run is late.
        close(actor, grant, grant.expires_at or now, "строк минув", now)
        if not grant.person.has_left(now):
            service = service_of(company, grant.service)
            text = f"Строк доступу «{service.name}: {service.role(grant.role).name}» закінчився."
            tell(grant.person.login, text, now)
    return count


def _close_all(actor: Actor, person: Person, grants: Iterable[Grant], now: datetime) -> int:
    count = 0
    for grant in grants:
        close(actor, grant, person.closes_at or now, "людина більше не працює", now)
        count += 1
    for request in AccessRequest.objects.filter(
        Q(person=person) | Q(asked_by=person), status=AccessRequest.Status.WAITING
    ):
        request.status = AccessRequest.Status.WITHDRAWN
        request.decided_at = now
        request.save(update_fields=["status", "decided_at"])
        record(actor, "request.withdrawn", f"request {request.pk}", now, because="людина пішла")
    return count


def _follow_standard(
    actor: Actor,
    company: Company,
    person: Person,
    held: list[Grant],
    without: set[Entitlement],
    now: datetime,
) -> tuple[int, int]:
    rules = company.standards.rules
    due = rules.entitlements(person.department, person.position) - without
    standing = {
        Entitlement(grant.service, grant.role): grant
        for grant in held
        if grant.source == Grant.Source.STANDARD
    }
    for access in sorted(standing.keys() - due):
        close(actor, standing[access], now, "за чинним стандартом не належить", now)
    for access in sorted(due - standing.keys()):
        grant = Grant.objects.create(
            person=person,
            service=access.service,
            role=access.role,
            source=Grant.Source.STANDARD,
            because=f"стандарт: {person.department} / {person.position}",
            opened_at=now,
        )
        record_grant(actor, "grant.opened", grant, now)
    return len(due - standing.keys()), len(standing.keys() - due)


def close(actor: Actor, grant: Grant, at: datetime, because: str, now: datetime) -> None:
    grant.closed_at = max(at, grant.opened_at)
    grant.closed_because = because
    grant.save(update_fields=["closed_at", "closed_because"])
    record_grant(actor, "grant.closed", grant, now, because=because)


def tell_closed(company: Company, grant: Grant, now: datetime) -> None:
    """Whoever loses an access hears it from the desk, and not from a page that will not open."""
    if grant.person.has_left(now):
        return
    service = service_of(company, grant.service)
    what = f"«{service.name}: {service.role(grant.role).name}»"
    text = f"Доступ {what} закрито: {grant.closed_because}. Ще потрібен? Подайте заявку."
    tell(grant.person.login, text, now)


def record_grant(
    actor: Actor, action: str, grant: Grant, now: datetime, **detail: str | int | None
) -> None:
    record(
        actor, action, grant.person.login, now,
        service=grant.service, role=grant.role, source=grant.source, grant=grant.pk, **detail,
    )  # fmt: skip


@transaction.atomic
def give_back(actor: Actor, company: Company, grant_id: int, reason: str, now: datetime) -> Grant:
    """End access early: one's own, or anyone's on a service one answers for.

    Access that comes from the standard is not given back here. It is up to the standard or to
    a review, or the next run would open it again.
    """
    grant = (
        Grant.objects.select_for_update(of=("self",))
        .select_related("person")
        .filter(pk=grant_id, closed_at__isnull=True)
        .first()
    )
    if grant is None:
        raise NotFound("Такого відкритого доступу немає.")
    service = service_of(company, grant.service)
    if not (
        actor.is_person(grant.person)
        or actor.is_operator
        or actor.login in {service.owner, service.deputy}
    ):
        # Whether the grant exists is nobody else's business.
        raise NotFound("Такого відкритого доступу немає.")
    if grant.source == Grant.Source.STANDARD:
        raise NotAllowed("Цей доступ дає стандарт посади. Його змінюють у стандарті або оглядом.")
    if not reason.strip():
        raise DeskError("Напишіть, чому доступ більше не потрібен.")
    close(actor, grant, now, reason.strip(), now)
    if not actor.is_person(grant.person):
        tell_closed(company, grant, now)
    ask_to_run(RUNNER, company, "access", now)
    return grant


def wanted_roles(company: Company, service_id: str, now: datetime) -> dict[str, str]:
    """Login -> the strongest role that is open now."""
    ranked = company.service(service_id).ranked
    held: dict[str, set[str]] = defaultdict(set)
    grants = Grant.objects.filter(open_grants(now), service=service_id)
    for login, role in grants.values_list("person__login", "role"):
        held[login].add(role)
    strongest = {login: highest_role(ranked, roles) for login, roles in held.items()}
    return {login: role for login, role in strongest.items() if role is not None}


def explained_roles(service_id: str) -> Mapping[str, set[str]]:
    """Login -> every role ever granted here. A role outside this set was given by hand."""
    explained: dict[str, set[str]] = defaultdict(set)
    grants = Grant.objects.filter(service=service_id).values_list("person__login", "role")
    for login, role in grants.distinct():
        explained[login].add(role)
    return explained


def until(grant: Grant, company: Company) -> str:
    return day_and_time(grant.expires_at, company) if grant.expires_at else "без строку"
