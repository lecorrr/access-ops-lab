"""The quarterly review: the owner of a service confirms every access or closes it."""

from datetime import datetime

from django.db import transaction

from accessops.company import Company, Service
from accessops.core.access import Entitlement
from accessops.registers.models import (
    Grant,
    KnownAccount,
    Person,
    Review,
    ReviewItem,
    StandardException,
)
from accessops.usecases.base import (
    RUNNER,
    Actor,
    DeskError,
    NotAllowed,
    NotFound,
    need_operator,
    need_person,
    record,
    service_of,
    tell_all,
)
from accessops.usecases.controls import ask_to_run
from accessops.usecases.grants import close, open_grants, tell_closed


def period_of(company: Company, now: datetime) -> str:
    day = now.astimezone(company.about.timezone)
    return f"{day.year}-Q{(day.month + 2) // 3}"


@transaction.atomic
def open_reviews(actor: Actor, company: Company, now: datetime) -> list[Review]:
    """Open this quarter's review for every service where somebody has more than the usual."""
    need_operator(actor)
    period = period_of(company, now)
    done = set(Review.objects.filter(period=period).values_list("service", flat=True))
    people = {person.login: person for person in Person.objects.all()}
    opened = []
    for service in company.services:
        if not service.roles or service.id in done:
            continue
        if service.owner not in people or service.deputy not in people:
            raise DeskError(f"Власника або заступника «{service.name}» немає серед людей.")
        rows = _worth_a_look(company, service, now)
        if not rows:
            record(actor, "review.not_needed", service.id, now, period=period)
            continue
        review = Review.objects.create(
            service=service.id,
            period=period,
            reviewer=people[service.owner],
            deputy=people[service.deputy],
            opened_at=now,
            due_at=company.about.week.end_of_day(now, company.policy.review_within_days),
        )
        for row in rows:
            row.review = review
        ReviewItem.objects.bulk_create(rows)
        record(actor, "review.opened", service.id, now, period=period, items=len(rows))
        text = f"Перегляд доступів до «{service.name}» за {period}: рядків {len(rows)}."
        tell_all({service.owner, service.deputy}, text, now)
        opened.append(review)
    return opened


def _worth_a_look(company: Company, service: Service, now: datetime) -> list[ReviewItem]:
    """The accesses to go through; none, when everybody has only what the standard gives.

    The weakest role that everybody gets by the standard is left out: going through forty
    identical lines teaches people to press "keep" without reading.
    """
    last_seen = {
        account.person_id: account.last_seen
        for account in KnownAccount.objects.filter(service=service.id, active=True)
    }
    grants = Grant.objects.filter(open_grants(now), service=service.id).select_related("person")
    return [
        ReviewItem(grant=grant, person=grant.person, last_seen=last_seen.get(grant.person_id))
        for grant in grants
        if not is_for_everyone(company, grant)
    ]


def is_for_everyone(company: Company, grant: Grant) -> bool:
    access = Entitlement(grant.service, grant.role)
    return (
        grant.source == Grant.Source.STANDARD
        and access in company.standards.rules.everyone
        and company.service(grant.service).ranked[0] == grant.role
    )


def _may_review(actor: Actor, review: Review) -> bool:
    return actor.is_person(review.reviewer) or actor.is_person(review.deputy)


@transaction.atomic
def decide_item(actor: Actor, item_id: int, keep: bool, now: datetime) -> ReviewItem:
    decider = need_person(actor)
    item = (
        ReviewItem.objects.select_for_update(of=("self",))
        .select_related("review__reviewer", "review__deputy", "person", "grant")
        .filter(pk=item_id)
        .first()
    )
    if item is None or not _may_review(actor, item.review):
        raise NotFound("Такого рядка немає у ваших переглядах.")
    if item.review.signed_at is not None:
        raise DeskError("Цей перегляд уже підписано.")
    if item.person_id == decider.pk:
        raise NotAllowed("Власний доступ переглядає заступник.")
    item.decision = ReviewItem.Decision.KEEP if keep else ReviewItem.Decision.CLOSE
    item.decided_by = decider
    item.decided_at = now
    item.save(update_fields=["decision", "decided_by", "decided_at"])
    return item


@transaction.atomic
def sign(actor: Actor, company: Company, review_id: int, now: datetime) -> Review:
    """Finish the review; what was marked for closing closes now."""
    need_person(actor)
    review = (
        Review.objects.select_for_update(of=("self",))
        .select_related("reviewer", "deputy")
        .filter(pk=review_id)
        .first()
    )
    if review is None or not _may_review(actor, review):
        raise NotFound("Такого перегляду немає серед ваших.")
    if review.signed_at is not None:
        raise DeskError("Цей перегляд уже підписано.")
    items = list(review.items.select_related("grant__person", "person", "decided_by"))
    undecided = sum(item.decision == ReviewItem.Decision.NONE for item in items)
    if undecided:
        raise DeskError(f"Лишилося рядків без рішення: {undecided}.")
    service = service_of(company, review.service)
    closing = [item for item in items if item.decision == ReviewItem.Decision.CLOSE]
    for item in closing:
        _close_reviewed(actor, company, item, review, now)
    review.signed_at = now
    review.signed_by = actor.login
    review.save(update_fields=["signed_at", "signed_by"])
    record(
        actor, "review.signed", service.id, now,
        period=review.period, kept=len(items) - len(closing), closed=len(closing),
    )  # fmt: skip
    if closing:
        ask_to_run(RUNNER, company, "access", now)
    return review


def _close_reviewed(
    actor: Actor, company: Company, item: ReviewItem, review: Review, now: datetime
) -> None:
    grant = item.grant
    if grant.closed_at is not None:
        return  # it ran out or was given back while the review was open
    because = f"перегляд {review.period}"
    if grant.source == Grant.Source.STANDARD:
        # Without this the standard would open the same access again within the hour.
        StandardException.objects.create(
            person=item.person,
            service=grant.service,
            role=grant.role,
            because=because,
            opened_at=now,
        )
    close(actor, grant, now, because, now)
    tell_closed(company, grant, now)


def late_reviews(now: datetime) -> list[Review]:
    return list(
        Review.objects.select_related("reviewer", "deputy").filter(
            signed_at__isnull=True, due_at__lt=now
        )
    )
