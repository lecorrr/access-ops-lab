"""Keep the list of people equal to the HR table: who joins, who moves, who leaves."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from django.db import transaction
from django.db.models import Q

from accessops.company import Company
from accessops.core.logins import login_for
from accessops.ports import HrRow
from accessops.registers.models import KnownAccount, Person
from accessops.usecases.base import (
    DESK_CHANNEL,
    Actor,
    DeskError,
    NotFound,
    day_and_time,
    need_operator,
    record,
    tell,
)
from accessops.usecases.controls import ask_to_run


class SyncRefused(DeskError):
    """The HR table would take access from too many people at once. Nothing was changed."""


@dataclass(slots=True)
class SyncResult:
    joined: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    leaving: list[str] = field(default_factory=list)
    staying: list[str] = field(default_factory=list)  # the last day was withdrawn, or a return

    @property
    def summary(self) -> str:
        return (
            f"прийшли: {len(self.joined)}, змінилися: {len(self.changed)}, "
            f"ідуть: {len(self.leaving)}, лишаються: {len(self.staying)}"
        )


@transaction.atomic
def sync_people(
    actor: Actor, company: Company, rows: Sequence[HrRow], now: datetime, confirmed: bool = False
) -> SyncResult:
    need_operator(actor)
    if not rows:
        raise SyncRefused("Кадрова таблиця порожня. Нічого не змінено.")
    known = {person.employee_id: person for person in Person.objects.select_for_update()}
    result = SyncResult()
    closing: list[Person] = []
    for row in rows:
        person = known.get(row.employee_id)
        if person is None:
            person = _join(actor, company, row, now)
            known[row.employee_id] = person
            result.joined.append(person.login)
            continue
        # The last day first: somebody who comes back has a new start date after the old last day.
        if _set_last_day(actor, company, person, row, now, result):
            closing.append(person)
        _update(actor, person, row, now, result)

    listed = {row.employee_id for row in rows}
    for person in known.values():
        if person.employee_id not in listed and not person.has_left(now):
            # Some HR systems export only the people who work there now.
            _leave(actor, company, person, _today(company, now), now, now, result)
            closing.append(person)

    losing_now = [person for person in closing if person.has_left(now)]
    working = sum(not person.has_left(now) for person in known.values()) + len(losing_now)
    if not confirmed and not company.policy.access.leavers_per_sync.allows(
        len(losing_now), working
    ):
        # Raising rolls the whole transaction back.
        raise SyncRefused(
            f"За цією таблицею доступ одразу втратили б {len(losing_now)} з {working} людей. "
            "Нічого не змінено: перевірте вивантаження або підтвердьте вручну."
        )
    _set_managers(rows, known)
    return result


def _today(company: Company, now: datetime) -> date:
    return now.astimezone(company.about.timezone).date()


def _closing_moment(company: Company, last_day: date) -> datetime:
    at = company.policy.access.last_day_closes_at
    return datetime.combine(last_day, at, tzinfo=company.about.timezone)


def _join(actor: Actor, company: Company, row: HrRow, now: datetime) -> Person:
    """Add somebody the desk has not seen. The first import also brings those who left long ago."""
    login = _free_login(row.full_name)
    email = row.email or f"{login}@{company.about.domain}"
    _refuse_taken_email(email, row.employee_id)
    person = Person.objects.create(
        employee_id=row.employee_id,
        login=login,
        full_name=row.full_name,
        email=email,
        department=row.department,
        position=row.position,
        start_date=row.start_date,
        last_day=row.last_day,
        closes_at=_closing_moment(company, row.last_day) if row.last_day else None,
    )
    # Somebody may have made accounts for them before they were in the table.
    KnownAccount.objects.filter(
        Q(login=login) | Q(email__iexact=email), person__isnull=True
    ).update(person=person)
    record(
        actor, "person.joined", person.login, now,
        position=row.position, department=row.department, start_date=row.start_date.isoformat(),
    )  # fmt: skip
    return person


def _refuse_taken_email(email: str, employee_id: str) -> None:
    other = Person.objects.filter(email__iexact=email).exclude(employee_id=employee_id).first()
    if other:
        raise SyncRefused(
            f"Адреса {email} є і в {other.employee_id}, і в {employee_id}. Нічого не змінено."
        )


def _free_login(full_name: str) -> str:
    """A login is never given twice, not even after its first owner has left."""
    base = login_for(full_name)
    taken = set(Person.objects.filter(login__startswith=base).values_list("login", flat=True))
    number = 1
    login = base
    while login in taken:
        number += 1
        login = f"{base}{number}"
    return login


def _update(actor: Actor, person: Person, row: HrRow, now: datetime, result: SyncResult) -> None:
    changes: dict[str, list[str]] = {}
    for name in ("full_name", "department", "position", "email", "start_date"):
        new = getattr(row, name)
        old = getattr(person, name)
        if new and new != old:
            changes[name] = [str(old), str(new)]
            setattr(person, name, new)
    if not changes:
        return
    if "email" in changes:
        _refuse_taken_email(person.email, person.employee_id)
    person.save(update_fields=list(changes))
    result.changed.append(person.login)
    record(actor, "person.changed", person.login, now, changes=changes)


def _set_last_day(
    actor: Actor, company: Company, person: Person, row: HrRow, now: datetime, result: SyncResult
) -> bool:
    """Follow the last day in the table; return whether the person is now leaving because of it."""
    if row.last_day is None:
        if person.last_day is None:
            return False
        came_back = row.start_date > person.last_day
        if person.closed_urgently and not came_back:
            return False  # closed at once by a person; an old table does not undo that
        person.last_day = person.closes_at = None
        person.closed_urgently = False
        person.save(update_fields=["last_day", "closes_at", "closed_urgently"])
        result.staying.append(person.login)
        record(actor, "person.stays", person.login, now)
        return False
    if person.closed_urgently or row.last_day == person.last_day:
        return False
    _leave(
        actor, company, person, row.last_day, _closing_moment(company, row.last_day), now, result
    )
    return True


def _leave(
    actor: Actor,
    company: Company,
    person: Person,
    last_day: date,
    closes_at: datetime,
    now: datetime,
    result: SyncResult | None = None,
) -> None:
    person.last_day = max(last_day, person.start_date)
    person.closes_at = closes_at
    person.save(update_fields=["last_day", "closes_at", "closed_urgently"])
    if result is not None:
        result.leaving.append(person.login)
    record(actor, "person.leaves", person.login, now, closes_at=closes_at.isoformat())
    when = day_and_time(closes_at, company)
    text = f"{person.full_name} ({person.position}) працює до {when}. Тоді закриються всі доступи."
    tell(DESK_CHANNEL, text, now)
    if person.manager and not person.manager.has_left(now):
        tell(person.manager.login, f"{text} Подбайте про передачу справ.", now)


def _set_managers(rows: Sequence[HrRow], known: dict[str, Person]) -> None:
    for row in rows:
        person = known[row.employee_id]
        manager = known.get(row.manager_id)
        manager_id = manager.pk if manager else None
        if person.manager_id != manager_id:
            person.manager = manager
            person.save(update_fields=["manager"])


@transaction.atomic
def close_at_once(actor: Actor, company: Company, login: str, reason: str, now: datetime) -> Person:
    """End a person's access now, without waiting for the HR table."""
    need_operator(actor)
    if not reason.strip():
        raise DeskError("Напишіть, чому доступ закривається негайно.")
    person = Person.objects.select_for_update().filter(login=login).first()
    if person is None:
        raise NotFound("Такої людини немає в реєстрі.")
    if person.has_left(now):
        raise DeskError("Доступ цієї людини вже закрито.")
    if actor.is_person(person):
        raise DeskError("Свій доступ так не закривають: попросіть колегу.")
    person.closed_urgently = True
    record(actor, "person.closed_at_once", person.login, now, reason=reason)
    _leave(actor, company, person, _today(company, now), now, now)
    ask_to_run(actor, company, "access", now)
    return person
