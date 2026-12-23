"""First passwords: sealed when an account is made, opened once by the person it belongs to."""

import secrets
from datetime import datetime, timedelta

from django.db import transaction

from accessops.company import Company, Service
from accessops.ports import EnvelopeStore
from accessops.registers.models import Envelope, Person
from accessops.usecases.base import (
    DESK_CHANNEL,
    Actor,
    DeskError,
    NotAllowed,
    NotFound,
    need_operator,
    need_person,
    record,
    service_of,
    tell,
)


def new_password() -> str:
    # Long enough to be the only factor, with the characters that composition rules ask for.
    return f"{secrets.token_urlsafe(18)}-aA1"


def envelope_path(service: Service, person: Person) -> str:
    return f"{person.login}/{service.id}"


def seal(
    company: Company,
    service: Service,
    store: EnvelopeStore,
    person: Person,
    password: str,
    now: datetime,
) -> Envelope:
    """Put a first password where only its owner can read it, once."""
    lives = timedelta(hours=company.policy.first_password_lives_hours)
    store.put(envelope_path(service, person), password, lives)
    with transaction.atomic():
        Envelope.objects.filter(person=person, service=service.id, opened_at__isnull=True).delete()
        return Envelope.objects.create(
            person=person, service=service.id, sealed_at=now, expires_at=now + lives
        )


def discard(service: Service, store: EnvelopeStore, person: Person) -> None:
    Envelope.objects.filter(person=person, service=service.id, opened_at__isnull=True).delete()
    store.discard(envelope_path(service, person))


def announce(company: Company, service: Service, person: Person, now: datetime) -> None:
    """Tell whoever can do something about a sealed password."""
    if service.id == company.about.sign_in:
        # Its owner cannot sign in to read it here, so an operator hands it over in person.
        text = f"Передайте {person.login} перший пароль до «{service.name}»: сторінка «Конверти»."
        tell(DESK_CHANNEL, text, now)
        return
    text = f"У «{service.name}» ({service.url}) у вас запис {person.login}. "
    text += "Пароль чекає в службі доступів, його видно один раз."
    tell(person.login, text, now)


def waiting_for(actor: Actor, now: datetime) -> list[Envelope]:
    if actor.person is None:
        return []
    return list(
        Envelope.objects.filter(person=actor.person, opened_at__isnull=True, expires_at__gt=now)
    )


def to_hand_over(actor: Actor, company: Company, now: datetime) -> list[Envelope]:
    """Sign-in passwords of people who cannot sign in yet."""
    need_operator(actor)
    return list(
        Envelope.objects.filter(
            service=company.about.sign_in, opened_at__isnull=True, expires_at__gt=now
        ).select_related("person")
    )


def open_envelope(
    actor: Actor, company: Company, envelope_id: int, store: EnvelopeStore, now: datetime
) -> str:
    """Return a first password to its owner. The second attempt gets nothing."""
    person = need_person(actor)
    envelope = _mark_opened(actor, envelope_id, now, "envelope.opened", person=person)
    return store.take(envelope_path(service_of(company, envelope.service), person))


def hand_over(
    actor: Actor, company: Company, envelope_id: int, store: EnvelopeStore, now: datetime
) -> str:
    """Return somebody else's sign-in password to an operator, who gives it to them in person.

    Only the sign-in service works this way: whoever cannot sign in cannot open an envelope. It
    makes its owner choose a new password at once, so what the operator saw does not last.
    """
    need_operator(actor)
    sign_in = company.about.sign_in
    if not Envelope.objects.filter(pk=envelope_id, service=sign_in).exists():
        raise NotAllowed("Цей пароль людина бачить сама, коли увійде до служби доступів.")
    envelope = _mark_opened(actor, envelope_id, now, "envelope.handed_over")
    return store.take(envelope_path(service_of(company, sign_in), envelope.person))


@transaction.atomic
def _mark_opened(
    actor: Actor, envelope_id: int, now: datetime, action: str, person: Person | None = None
) -> Envelope:
    """Mark the envelope before the password is fetched.

    If the fetch then fails, the password is lost and has to be set anew, which is better than
    showing it twice.
    """
    waiting = Envelope.objects.select_for_update(of=("self",)).filter(opened_at__isnull=True)
    if person is not None:
        waiting = waiting.filter(person=person)
    envelope = waiting.select_related("person").filter(pk=envelope_id).first()
    if envelope is None:
        raise NotFound("Такого конверта немає, або його вже відкрили.")
    if envelope.expires_at <= now:
        raise DeskError("Строк конверта минув. Попросіть службу доступів видати новий.")
    envelope.opened_at = now
    envelope.opened_by = actor.login
    envelope.save(update_fields=["opened_at", "opened_by"])
    record(actor, action, envelope.person.login, now, service=envelope.service)
    return envelope
