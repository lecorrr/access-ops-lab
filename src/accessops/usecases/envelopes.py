"""First passwords: sealed when an account is made, opened once by the person it belongs to."""

from datetime import datetime

from django.db import transaction

from accessops.company import Company
from accessops.ports import EnvelopeStore
from accessops.registers.models import Envelope
from accessops.usecases.accounts import envelope_path
from accessops.usecases.base import Actor, DeskError, NotFound, need_person, record, service_of


def waiting_for(actor: Actor, now: datetime) -> list[Envelope]:
    if actor.person is None:
        return []
    return list(
        Envelope.objects.filter(person=actor.person, opened_at__isnull=True, expires_at__gt=now)
    )


def open_envelope(
    actor: Actor, company: Company, envelope_id: int, store: EnvelopeStore, now: datetime
) -> str:
    """Return a first password to its owner. The second attempt gets nothing.

    The row is marked before the password is fetched. If the fetch then fails, the password is
    lost and has to be set anew, which is better than showing it twice.
    """
    person = need_person(actor)
    with transaction.atomic():
        envelope = (
            Envelope.objects.select_for_update()
            .filter(pk=envelope_id, person=person, opened_at__isnull=True)
            .first()
        )
        if envelope is None:
            raise NotFound("Такого конверта немає, або його вже відкрили.")
        if envelope.expires_at <= now:
            raise DeskError("Строк конверта минув. Попросіть службу доступів видати новий.")
        envelope.opened_at = now
        envelope.opened_by = actor.login
        envelope.save(update_fields=["opened_at", "opened_by"])
        record(actor, "envelope.opened", person.login, now, service=envelope.service)
    return store.take(envelope_path(service_of(company, envelope.service), person))
