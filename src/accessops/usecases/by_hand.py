"""Services without an API: a person makes the change, and an exported list proves it."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from django.db import transaction

from accessops.company import Company, Service
from accessops.core import access as rules
from accessops.core.access import Account, Step, StepKind
from accessops.registers.models import AccessStep, Finding, KnownAccount, Person
from accessops.usecases import findings
from accessops.usecases.accounts import Outcome, compare, people_by_login, remember, report
from accessops.usecases.base import (
    DESK_CHANNEL,
    RUNNER,
    Actor,
    DeskError,
    NotFound,
    need_operator,
    record,
    service_of,
    tell,
)
from accessops.usecases.controls import ask_to_run
from accessops.usecases.credentials import CLOSING, door_closed
from accessops.usecases.grants import bring_up_to_date


def plan(actor: Actor, company: Company, service_id: str, now: datetime) -> Outcome:
    """The same comparison against the last known list; the steps become tasks for a person."""
    need_operator(actor)
    service = service_of(company, service_id)
    accounts = [
        Account(one.external_id, one.login, one.email, one.role or None, one.active, one.last_seen)
        for one in KnownAccount.objects.filter(service=service.id)
    ]
    comparison = compare(company, service, accounts, now)
    outcome = Outcome(service.id, findings=report(service, comparison.findings, now))
    people = people_by_login(step.login for step in comparison.steps)
    with transaction.atomic():
        waiting = {
            (task.person.login, task.kind, task.external_id): task
            for task in AccessStep.objects.select_for_update(of=("self",))
            .select_related("person")
            .filter(service=service.id, status=AccessStep.Status.OPEN)
        }
        for step in comparison.steps:
            key = (step.login, step.kind.value, step.external_id or "")
            task = waiting.pop(key, None)
            if task is None:
                _open_task(actor, service, people[step.login], step, now)
            elif task.role != (step.role or ""):
                task.role = step.role or ""
                task.save(update_fields=["role"])
        for task in waiting.values():
            _finish(company, task, AccessStep.Status.DROPPED, actor, "більше не потрібно", now)
    outcome.waiting = len(comparison.steps)
    return outcome


def _open_task(actor: Actor, service: Service, person: Person, step: Step, now: datetime) -> None:
    urgent = step.kind is StepKind.DISABLE
    AccessStep.objects.create(
        person=person,
        service=service.id,
        kind=step.kind.value,
        role=step.role or "",
        cause=step.cause.value,
        external_id=step.external_id or "",
        by_hand=True,
        status=AccessStep.Status.OPEN,
        opened_at=now,
        # Closing waits for nobody; opening has until the end of the next day.
        due_at=now + (timedelta(hours=2) if urgent else timedelta(days=1)),
    )
    record(
        actor, "task.opened", person.login, now,
        service=service.id, kind=step.kind.value, role=step.role, cause=step.cause.value,
    )  # fmt: skip


def _finish(
    company: Company, task: AccessStep, status: str, actor: Actor, note: str, now: datetime
) -> None:
    task.status = status
    task.finished_at = now
    task.finished_by = actor.login
    task.note = note
    task.save(update_fields=["status", "finished_at", "finished_by", "note"])
    record(
        actor, f"task.{status}", task.person.login, now,
        service=task.service, kind=task.kind, role=task.role,
    )  # fmt: skip
    if task.kind in CLOSING:
        door_closed(company, task.service, now)


@transaction.atomic
def finish_task(
    actor: Actor, company: Company, task_id: int, note: str, now: datetime
) -> AccessStep:
    """An operator has done by hand what a task asked for.

    The account is remembered as they say, marked unconfirmed until the next list exported from
    the service shows the same.
    """
    need_operator(actor)
    task = (
        AccessStep.objects.select_for_update(of=("self",))
        .select_related("person")
        .filter(pk=task_id, status=AccessStep.Status.OPEN)
        .first()
    )
    if task is None:
        raise NotFound("Такого відкритого завдання немає.")
    service = service_of(company, task.service)
    if task.kind == StepKind.CREATE.value:
        KnownAccount.objects.create(
            service=service.id,
            external_id=task.person.login,  # as in the lists that are imported later
            login=task.person.login,
            email=task.person.email,
            role=task.role,
            active=True,
            person=task.person,
            first_seen_at=now,
            checked_at=now,
            confirmed=False,
        )
    else:
        account = KnownAccount.objects.get(service=service.id, external_id=task.external_id)
        if task.kind == StepKind.SET_ROLE.value:
            account.role = task.role
        else:
            account.active = task.kind == StepKind.ENABLE.value
        account.confirmed = False
        account.checked_at = now
        account.save(update_fields=["role", "active", "confirmed", "checked_at"])
    _finish(company, task, AccessStep.Status.DONE, actor, note.strip(), now)
    return task


def import_list(
    actor: Actor, company: Company, service_id: str, accounts: Sequence[Account], now: datetime
) -> Outcome:
    """Take the user list exported from a service as the truth about it."""
    need_operator(actor)
    service = service_of(company, service_id)
    if not service.by_hand:
        raise DeskError("Цей сервіс служба доступів читає сама.")
    if not accounts:
        raise DeskError("У списку немає жодного запису. Перевірте файл.")
    if not Person.objects.exists():
        raise DeskError("Кадрову таблицю ще не прочитано, тож нема з ким звіряти.")
    if unknown := {one.role for one in accounts if one.role} - set(service.ranked):
        raise DeskError(f"У реєстрі немає ролей: {', '.join(sorted(unknown))}.")
    claimed = {
        one.login: one for one in KnownAccount.objects.filter(service=service.id, confirmed=False)
    }
    people = [
        rules.Person(person.login, person.email, person.has_left(now))
        for person in Person.objects.all()
    ]
    remember(service, accounts, rules.owners_of(accounts, people), now)
    really = {one.login: one for one in accounts}
    wrong = sorted(
        login
        for login, claim in claimed.items()
        if (login in really and really[login].active) != claim.active
    )
    record(actor, "list.imported", service.id, now, accounts=len(accounts), not_as_said=wrong)
    if wrong:
        text = f"«{service.name}»: позначено зробленим, але у списку не так: {', '.join(wrong)}."
        tell(DESK_CHANNEL, text, now)
    findings.sync({Finding.Kind.LIST_OLD}, service.id, [], now)
    # A new service comes with a deploy, and its first list with whoever deployed it. Compared with
    # grants that nobody has opened yet, everybody in it would look like a stranger.
    bring_up_to_date(RUNNER, company, now)
    if service.plan is not None:
        # Who has a seat is known now, so the costs are counted anew.
        ask_to_run(actor, company, "seats", now)
    return plan(actor, company, service_id, now)
