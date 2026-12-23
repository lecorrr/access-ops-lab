"""Requests for access and for new services: who may ask, who decides, what follows."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import QuerySet

from accessops.company import Company, Service, ServiceRole
from accessops.core.approvals import (
    RequestRefused,
    Voice,
    can_be_approved,
    check_days,
    may_decide,
    voice_of,
)
from accessops.core.money import Money
from accessops.registers.models import (
    AccessRequest,
    Approval,
    Grant,
    Person,
    ServiceRequest,
)
from accessops.usecases.base import (
    DESK_CHANNEL,
    RUNNER,
    Actor,
    DeskError,
    NotAllowed,
    NotFound,
    day_and_time,
    need_operator,
    need_person,
    record,
    service_of,
    tell,
    tell_all,
)
from accessops.usecases.controls import ask_to_run
from accessops.usecases.grants import close, open_grants, record_grant


def role_of(service: Service, role_id: str) -> ServiceRole:
    try:
        return service.role(role_id)
    except KeyError as error:
        raise NotFound(f"У «{service.name}» немає ролі «{role_id}».") from error


def answer_by(company: Company, now: datetime) -> datetime:
    hours = company.policy.answer_requests_within_hours
    return company.about.week.add(now, timedelta(hours=hours))


@dataclass(frozen=True, slots=True)
class Ask:
    service: str
    role: str
    days: int | None  # None: without an end date
    reason: str


@transaction.atomic
def ask_for_access(
    actor: Actor, company: Company, for_login: str, ask: Ask, now: datetime
) -> AccessRequest:
    asker = need_person(actor)
    person = Person.objects.filter(login=for_login).first()
    if person is None or not _may_ask_for(actor, person):
        raise NotFound("Просити можна для себе або для своєї команди.")
    if person.has_left(now):
        raise DeskError("Ця людина більше не працює.")
    service = service_of(company, ask.service)
    role = role_of(service, ask.role)
    if not ask.reason.strip():
        raise DeskError("Напишіть, для чого потрібен доступ.")
    try:
        check_days(role.terms, ask.days)
    except RequestRefused as error:
        raise DeskError(str(error)) from error
    _refuse_what_is_there(service, role, person, now)
    involved = {asker.login, person.login}
    if not can_be_approved(role.approval, company.deciders(service), involved):
        raise DeskError("Нікому погодити цю заявку: усі, хто може, у ній згадані.")

    request = AccessRequest.objects.create(
        person=person,
        asked_by=asker,
        service=service.id,
        role=role.id,
        days=ask.days,
        reason=ask.reason.strip(),
        asked_at=now,
        answer_by=answer_by(company, now),
    )
    record(
        actor, "request.made", f"request {request.pk}", now,
        person=person.login, service=service.id, role=role.id, days=ask.days,
    )  # fmt: skip
    if not role.approval:
        _approve(actor, company, request, now)
        return request
    _ask_deciders(company, service, role, request, set(role.approval), now)
    return request


def _may_ask_for(actor: Actor, person: Person) -> bool:
    asker = actor.person
    mine = asker is not None and person.manager_id == asker.pk
    return actor.is_person(person) or actor.is_operator or mine


def _refuse_what_is_there(
    service: Service, role: ServiceRole, person: Person, now: datetime
) -> None:
    if AccessRequest.objects.filter(
        person=person, service=service.id, role=role.id, status=AccessRequest.Status.WAITING
    ).exists():
        raise DeskError("Така заявка вже чекає на рішення.")
    stronger = service.ranked[service.ranked.index(role.id) :]
    permanent = Grant.objects.filter(
        open_grants(now), person=person, service=service.id, role__in=stronger, expires_at=None
    )
    if permanent.exists():
        raise DeskError("Цей доступ уже є, і він без строку.")


def _ask_deciders(
    company: Company,
    service: Service,
    role: ServiceRole,
    request: AccessRequest,
    voices: set[Voice],
    now: datetime,
) -> None:
    involved = {request.asked_by.login, request.person.login}
    decided = {approval.decided_by.login for approval in request.approvals.all()}
    deciders: set[str] = set()
    for voice in voices:
        deciders |= may_decide(voice, company.deciders(service), involved, decided)
    term = f"на {request.days} дн." if request.days else "без строку."
    text = (
        f"Заявка №{request.pk}: {request.person.full_name} просить «{role.name}» у "
        f"«{service.name}» {term} Відповісти до {day_and_time(request.answer_by, company)}."
    )
    tell_all(deciders, text, now)


def outstanding(company: Company, request: AccessRequest) -> list[Voice]:
    given = {approval.voice for approval in request.approvals.all()}
    role = role_of(service_of(company, request.service), request.role)
    return [voice for voice in role.approval if voice.value not in given]


def voice_in(company: Company, request: AccessRequest, login: str) -> Voice | None:
    """The voice this person has in a waiting request; None when it is not theirs to decide."""
    if request.status != AccessRequest.Status.WAITING:
        return None
    return voice_of(
        login,
        outstanding(company, request),
        company.deciders(service_of(company, request.service)),
        {request.asked_by.login, request.person.login},
        {approval.decided_by.login for approval in request.approvals.all()},
    )


@transaction.atomic
def decide(
    actor: Actor, company: Company, request_id: int, agreed: bool, comment: str, now: datetime
) -> AccessRequest:
    decider = need_person(actor)
    request = (
        AccessRequest.objects.select_for_update(of=("self",))
        .select_related("person", "asked_by")
        .filter(pk=request_id)
        .first()
    )
    if request is None:
        raise NotFound("Такої заявки немає.")
    if request.status != AccessRequest.Status.WAITING:
        raise DeskError("За цією заявкою вже є рішення.")
    voice = voice_in(company, request, actor.login)
    if voice is None:
        raise NotAllowed("Рішення за цією заявкою не за вами.")
    if request.person.has_left(now):
        raise DeskError("Ця людина більше не працює.")
    if not agreed and not comment.strip():
        raise DeskError("Напишіть, чому відмовляєте.")
    Approval.objects.create(
        request=request,
        for_person=request.person,
        voice=voice.value,
        decided_by=decider,
        agreed=agreed,
        comment=comment.strip(),
        decided_at=now,
    )
    record(
        actor, "request.agreed" if agreed else "request.refused", f"request {request.pk}", now,
        voice=voice.value, person=request.person.login, service=request.service, role=request.role,
    )  # fmt: skip
    if not agreed:
        request.status = AccessRequest.Status.REFUSED
        request.decided_at = now
        request.save(update_fields=["status", "decided_at"])
        tell(request.asked_by.login, f"Заявку №{request.pk} відхилено: {comment.strip()}", now)
    elif left := outstanding(company, request):
        service = service_of(company, request.service)
        role = service.role(request.role)
        _ask_deciders(company, service, role, request, set(left), now)
    else:
        _approve(actor, company, request, now)
    return request


def _approve(actor: Actor, company: Company, request: AccessRequest, now: datetime) -> None:
    request.status = AccessRequest.Status.APPROVED
    request.decided_at = now
    request.save(update_fields=["status", "decided_at"])
    # A second request for the same role prolongs it.
    for earlier in Grant.objects.select_for_update().filter(
        person=request.person,
        service=request.service,
        role=request.role,
        source=Grant.Source.REQUEST,
        closed_at__isnull=True,
    ):
        close(actor, earlier, now, f"замінено заявкою №{request.pk}", now)
    grant = Grant.objects.create(
        person=request.person,
        service=request.service,
        role=request.role,
        source=Grant.Source.REQUEST,
        request=request,
        because=f"заявка №{request.pk}: {request.reason}",
        opened_at=now,
        expires_at=now + timedelta(days=request.days) if request.days else None,
    )
    record_grant(actor, "grant.opened", grant, now, request=request.pk)
    service = service_of(company, request.service)
    until = f"до {day_and_time(grant.expires_at, company)}" if grant.expires_at else "без строку"
    text = f"Заявку №{request.pk} погоджено: «{service.role(request.role).name}» у "
    text += f"«{service.name}» {until}. Доступ з'явиться за кілька хвилин."
    tell_all({request.person.login, request.asked_by.login}, text, now)
    ask_to_run(RUNNER, company, "access", now)


@transaction.atomic
def withdraw(actor: Actor, request_id: int, now: datetime) -> AccessRequest:
    request = (
        AccessRequest.objects.select_for_update(of=("self",))
        .select_related("person", "asked_by")
        .filter(pk=request_id)
        .first()
    )
    if request is None or not (
        actor.is_person(request.person) or actor.is_person(request.asked_by)
    ):
        raise NotFound("Такої заявки немає.")
    if request.status != AccessRequest.Status.WAITING:
        raise DeskError("За цією заявкою вже є рішення.")
    request.status = AccessRequest.Status.WITHDRAWN
    request.decided_at = now
    request.save(update_fields=["status", "decided_at"])
    record(actor, "request.withdrawn", f"request {request.pk}", now)
    return request


def visible_requests(actor: Actor, company: Company) -> QuerySet[AccessRequest]:
    """Everybody sees their own requests, a decider sees those of their services, the desk all."""
    requests = AccessRequest.objects.select_related("person", "asked_by").prefetch_related(
        "approvals__decided_by"
    )
    if actor.may_read_registers:
        return requests
    if actor.person is None:
        return requests.none()
    mine = requests.filter(person=actor.person) | requests.filter(asked_by=actor.person)
    services = [
        service.id
        for service in company.services
        if any(
            actor.login in company.deciders(service).speaking_for(voice)
            for role in service.roles
            for voice in role.approval
        )
    ]
    return (mine | requests.filter(service__in=services)).distinct()


# --- a service that is not in the register yet


@dataclass(frozen=True, slots=True)
class Wish:
    name: str
    what_for: str
    instead_of: str
    data: str
    people_count: int
    monthly_price: Decimal
    currency: str


@transaction.atomic
def ask_for_service(actor: Actor, company: Company, wish: Wish, now: datetime) -> ServiceRequest:
    asker = need_person(actor)
    if not wish.name.strip() or not wish.what_for.strip():
        raise DeskError("Напишіть, що це за сервіс і для чого він потрібен.")
    if wish.data not in ServiceRequest.Data.values:
        raise DeskError("Оберіть, які дані потраплять у сервіс.")
    if wish.currency != company.about.currency and wish.currency not in company.about.rates:
        raise DeskError(f"Для валюти {wish.currency} немає облікового курсу.")
    try:
        price = Money(wish.monthly_price, wish.currency)
    except ValueError as error:
        raise DeskError("Ціна записується з двома знаками після коми.") from error
    request = ServiceRequest.objects.create(
        asked_by=asker,
        name=wish.name.strip(),
        what_for=wish.what_for.strip(),
        instead_of=wish.instead_of.strip(),
        data=wish.data,
        people_count=wish.people_count,
        monthly_price=price.amount,
        currency=price.currency,
        asked_at=now,
        answer_by=answer_by(company, now),
    )
    record(actor, "service.asked", f"service request {request.pk}", now, name=request.name)
    text = f"Просять новий сервіс «{request.name}» (№{request.pk}): {request.what_for}"
    deciders = {company.about.security, company.about.security_deputy} - {asker.login}
    tell_all(deciders | {DESK_CHANNEL}, text, now)
    return request


def may_decide_on_services(actor: Actor, company: Company) -> bool:
    return actor.login in {company.about.security, company.about.security_deputy}


@transaction.atomic
def decide_on_service(
    actor: Actor, company: Company, request_id: int, agreed: bool, comment: str, now: datetime
) -> ServiceRequest:
    decider = need_person(actor)
    if not may_decide_on_services(actor, company):
        raise NotAllowed("Нові сервіси погоджує безпека.")
    request = _lock_service_request(request_id, ServiceRequest.Status.WAITING)
    if request.asked_by_id == decider.pk:
        raise NotAllowed("Свою заявку погоджує хтось інший.")
    if not agreed and not comment.strip():
        raise DeskError("Напишіть, чому відмовляєте.")
    request.status = ServiceRequest.Status.APPROVED if agreed else ServiceRequest.Status.REFUSED
    request.decided_by = decider
    request.decided_at = now
    request.comment = comment.strip()
    request.save(update_fields=["status", "decided_by", "decided_at", "comment"])
    record(
        actor, "service.agreed" if agreed else "service.refused",
        f"service request {request.pk}", now,
    )  # fmt: skip
    answer = "погоджено, вносимо в реєстр" if agreed else f"відхилено: {comment.strip()}"
    tell(request.asked_by.login, f"Сервіс «{request.name}» {answer}.", now)
    return request


@transaction.atomic
def mark_registered(
    actor: Actor, company: Company, request_id: int, service_id: str, now: datetime
) -> ServiceRequest:
    """Close the request once the service really is in the register."""
    need_operator(actor)
    service = service_of(company, service_id)
    request = _lock_service_request(request_id, ServiceRequest.Status.APPROVED)
    request.status = ServiceRequest.Status.REGISTERED
    request.service = service.id
    request.save(update_fields=["status", "service"])
    record(actor, "service.registered", service.id, now, request=request.pk)
    tell(request.asked_by.login, f"«{service.name}» уже в реєстрі. Просіть доступ заявкою.", now)
    return request


def _lock_service_request(request_id: int, status: str) -> ServiceRequest:
    request = (
        ServiceRequest.objects.select_for_update(of=("self",))
        .select_related("asked_by")
        .filter(pk=request_id)
        .first()
    )
    if request is None:
        raise NotFound("Такої заявки немає.")
    if request.status != status:
        raise DeskError("Заявка вже на іншому кроці.")
    return request
