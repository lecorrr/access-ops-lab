"""What every use case shares: who is asking, the journal, notices and locks."""

import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.db import connection

from accessops.company import Company, Service
from accessops.registers.models import JournalEntry, Notice, Person
from accessops.usecases.errors import Busy, DeskError, NotAllowed, NotFound

__all__ = [
    "CONSOLE",
    "DESK_CHANNEL",
    "RUNNER",
    "Actor",
    "Busy",
    "DeskError",
    "NotAllowed",
    "NotFound",
    "day_and_time",
    "lock_key",
    "need_operator",
    "need_person",
    "only_one",
    "record",
    "service_of",
    "take_turns",
    "tell",
    "tell_all",
]

DESK_CHANNEL = "#it-desk"


@dataclass(frozen=True, slots=True)
class Actor:
    """Who is asking. The web builds it from the session, never from the request."""

    login: str
    person: Person | None = None
    is_operator: bool = False
    is_auditor: bool = False

    @property
    def may_read_registers(self) -> bool:
        return self.is_operator or self.is_auditor

    def is_person(self, person: Person) -> bool:
        return self.person is not None and self.person.pk == person.pk


# Neither is a login: those are made of two names with a dot between them.
RUNNER = Actor("runner", is_operator=True)  # the regular duties
CONSOLE = Actor("console", is_operator=True)  # whoever types commands on the server


def need_operator(actor: Actor) -> None:
    if not actor.is_operator:
        raise NotAllowed("Це може зробити лише оператор служби доступів.")


def need_person(actor: Actor) -> Person:
    if actor.person is None:
        raise NotAllowed("Це робить людина зі свого облікового запису.")
    return actor.person


def service_of(company: Company, service_id: str) -> Service:
    try:
        return company.service(service_id)
    except KeyError as error:
        raise NotFound(f"Сервісу «{service_id}» немає в реєстрі.") from error


def record(actor: Actor, action: str, subject: str, now: datetime, **detail: Any) -> None:
    """Add to the journal. Ids, roles and reasons only: no secrets and no message texts."""
    JournalEntry.objects.create(
        at=now, actor=actor.login, action=action, subject=subject, detail=detail
    )


def tell(to: str, text: str, now: datetime, urgent: bool = False) -> None:
    """Queue a message. It goes out only if the surrounding transaction commits."""
    Notice.objects.create(to=to, text=text, created_at=now, next_try_at=now, urgent=urgent)


def tell_all(logins: set[str], text: str, now: datetime) -> None:
    for login in sorted(logins):
        tell(login, text, now)


def lock_key(name: str) -> int:
    return zlib.crc32(name.encode())


@contextmanager
def only_one(name: str) -> Iterator[None]:
    """Hold a database-wide lock while calls to the outside are made.

    A row lock would keep a transaction open during network calls. This one belongs to the
    connection, so a process that dies lets go of it.
    """
    key = lock_key(name)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
        row = cursor.fetchone()
        if not row or not row[0]:
            raise Busy("Це саме зараз робить інший запуск. Спробуйте за хвилину.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [key])


def take_turns(name: str) -> None:
    """Wait for whoever does the same in another process, until the end of our transaction."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_key(name)])


def day_and_time(moment: datetime, company: Company) -> str:
    return moment.astimezone(company.about.timezone).strftime("%d.%m.%Y %H:%M")
