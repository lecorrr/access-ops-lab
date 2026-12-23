"""Bring the accounts of a service to what the register says, and report the rest."""

import secrets
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db import transaction

from accessops.company import Company, Service
from accessops.core import access as rules
from accessops.core.access import Account, Cause, Step, StepKind
from accessops.ports import EnvelopeStore, NewAccount, OutsideError, ServiceConnector
from accessops.registers.models import AccessStep, Envelope, Finding, KnownAccount, Person
from accessops.usecases import findings
from accessops.usecases.base import (
    DESK_CHANNEL,
    Actor,
    DeskError,
    NotFound,
    need_operator,
    only_one,
    record,
    service_of,
    tell,
)
from accessops.usecases.grants import explained_roles, wanted_roles

ACCOUNT_FINDINGS = {
    rules.FindingKind.UNKNOWN_ACCOUNT: Finding.Kind.UNKNOWN_ACCOUNT,
    rules.FindingKind.NOT_APPROVED: Finding.Kind.NOT_APPROVED,
    rules.FindingKind.ROLE_RAISED: Finding.Kind.ROLE_RAISED,
    rules.FindingKind.SECOND_ACCOUNT: Finding.Kind.SECOND_ACCOUNT,
}
# Closing comes first, and what gives more rights comes last.
ORDER = [StepKind.DISABLE, StepKind.SET_ROLE, StepKind.ENABLE, StepKind.CREATE]


@dataclass(slots=True)
class Outcome:
    service: str
    done: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    waiting: int = 0  # tasks for a person
    held_back: int = 0  # closures that need a confirmation
    findings: int = 0

    @property
    def needs_a_person(self) -> bool:
        return bool(self.failed or self.waiting or self.held_back or self.findings)


def reconcile(
    actor: Actor,
    company: Company,
    service_id: str,
    connector: ServiceConnector,
    envelopes: EnvelopeStore,
    now: datetime,
    confirmed: bool = False,
) -> Outcome:
    """Compare a service that has an API with the register, and settle what can be explained."""
    need_operator(actor)
    service = service_of(company, service_id)
    with only_one(f"accounts {service.id}"):
        accounts = connector.accounts()
        comparison = _compare(company, service, accounts, now)
        remember(service, accounts, comparison.owners, now)
        outcome = Outcome(service.id)
        outcome.findings = _report(service, comparison.findings, now)
        steps, outcome.held_back = _hold_mass_closing(
            company, service, comparison.steps, accounts, confirmed, now
        )
        people = _people_by_login(step.login for step in steps)
        for step in sorted(steps, key=lambda step: ORDER.index(step.kind)):
            person = people[step.login]
            problem = _perform(company, service, connector, envelopes, person, step, now)
            _log_step(actor, service, person, step, problem, now)
            line = f"{step.kind.value} {step.login}"
            (outcome.failed if problem else outcome.done).append(line)
        if steps:
            # What the pages show is what the service answers now, not what we meant to do.
            remember(service, connector.accounts(), comparison.owners, now)
        return outcome


def _compare(
    company: Company, service: Service, accounts: Sequence[Account], now: datetime
) -> rules.Comparison:
    return rules.compare(
        ranked=service.ranked,
        wanted=wanted_roles(company, service.id, now),
        explained=explained_roles(service.id),
        accounts=accounts,
        people=[
            rules.Person(person.login, person.email, person.has_left(now))
            for person in Person.objects.all()
        ],
        robots=[robot.login for robot in service.robots],
    )


def _people_by_login(logins: Iterable[str]) -> dict[str, Person]:
    return {person.login: person for person in Person.objects.filter(login__in=set(logins))}


@transaction.atomic
def remember(
    service: Service,
    accounts: Sequence[Account],
    owners: Mapping[str, str],
    now: datetime,
) -> None:
    """Replace what we know about the service's accounts with what it has just said."""
    known = {one.external_id: one for one in KnownAccount.objects.filter(service=service.id)}
    people = _people_by_login(owners.values())
    by_login = {person.login: person for person in Person.objects.all()} if accounts else {}
    present = set()
    for account in accounts:
        present.add(account.external_id)
        row = known.get(account.external_id) or KnownAccount(
            service=service.id, external_id=account.external_id, first_seen_at=now
        )
        owner = owners.get(account.external_id)
        row.person = people[owner] if owner else by_login.get(account.login)
        row.login = account.login
        row.email = account.email
        row.role = account.role or ""
        row.active = account.active
        row.last_seen = account.last_seen
        row.checked_at = now
        row.confirmed = True
        row.save()
    KnownAccount.objects.filter(service=service.id).exclude(external_id__in=present).delete()


def _report(service: Service, found: Collection[rules.Finding], now: datetime) -> int:
    current = [
        findings.Seen(
            ACCOUNT_FINDINGS[one.kind],
            service.id,
            one.account.login,
            _explain(service, one),
            one.login,
        )
        for one in found
    ]
    return findings.sync(set(ACCOUNT_FINDINGS.values()), service.id, current, now)


def _explain(service: Service, finding: rules.Finding) -> str:
    account = finding.account
    role = service.role(account.role).name if account.role else "без ролі"
    match finding.kind:
        case rules.FindingKind.UNKNOWN_ACCOUNT:
            return f"Запис {account.login} ({role}) не належить нікому з кадрової таблиці."
        case rules.FindingKind.NOT_APPROVED:
            return f"{account.login} має доступ «{role}», якого немає в реєстрі."
        case rules.FindingKind.ROLE_RAISED:
            return f"{account.login} має роль «{role}», вищу за погоджену."
        case rules.FindingKind.SECOND_ACCOUNT:
            return f"Другий запис тієї самої людини: {account.login} ({role})."


def _hold_mass_closing(
    company: Company,
    service: Service,
    steps: Sequence[Step],
    accounts: Sequence[Account],
    confirmed: bool,
    now: datetime,
) -> tuple[list[Step], int]:
    """Many closures at once are more often a mistake in the data than a bad day."""
    closing = [step for step in steps if step.kind is StepKind.DISABLE]
    active = sum(account.active for account in accounts)
    allowed = company.policy.access.closures_per_run.allows(len(closing), active)
    held = [] if allowed or confirmed else closing
    text = f"{len(held)} з {active} записів треба закрити одночасно. Чекаємо на підтвердження."
    seen = [findings.Seen(Finding.Kind.CLOSURES_HELD, service.id, service.id, text)] if held else []
    findings.sync({Finding.Kind.CLOSURES_HELD}, service.id, seen, now)
    return [step for step in steps if step not in held], len(held)


def _perform(
    company: Company,
    service: Service,
    connector: ServiceConnector,
    envelopes: EnvelopeStore,
    person: Person,
    step: Step,
    now: datetime,
) -> str:
    """Do one step; return what went wrong, or an empty string. One failure stops nothing else."""
    try:
        match step.kind:
            case StepKind.CREATE:
                _create(company, service, connector, envelopes, person, step, now)
            case StepKind.ENABLE:
                connector.enable(step.external_id or "")
            case StepKind.SET_ROLE:
                connector.set_role(step.external_id or "", step.role or "")
            case StepKind.DISABLE:
                connector.disable(step.external_id or "")
    except OutsideError as error:
        return str(error)
    return ""


def new_password() -> str:
    # Long enough to be the only factor, with the characters that composition rules ask for.
    return f"{secrets.token_urlsafe(18)}-aA1"


def _create(
    company: Company,
    service: Service,
    connector: ServiceConnector,
    envelopes: EnvelopeStore,
    person: Person,
    step: Step,
    now: datetime,
) -> None:
    password = new_password()
    seal(company, service, envelopes, person, password, now)
    first, _, last = person.full_name.partition(" ")
    try:
        connector.create(
            NewAccount(person.login, person.email, first, last), step.role or "", password
        )
    except OutsideError:
        discard(service, envelopes, person)
        raise


def seal(
    company: Company,
    service: Service,
    envelopes: EnvelopeStore,
    person: Person,
    password: str,
    now: datetime,
) -> Envelope:
    """Put a first password where only its owner can read it, once."""
    lives = timedelta(hours=company.policy.first_password_lives_hours)
    envelopes.put(envelope_path(service, person), password, lives)
    with transaction.atomic():
        Envelope.objects.filter(person=person, service=service.id, opened_at__isnull=True).delete()
        return Envelope.objects.create(
            person=person, service=service.id, sealed_at=now, expires_at=now + lives
        )


def discard(service: Service, envelopes: EnvelopeStore, person: Person) -> None:
    Envelope.objects.filter(person=person, service=service.id, opened_at__isnull=True).delete()
    envelopes.discard(envelope_path(service, person))


def envelope_path(service: Service, person: Person) -> str:
    return f"{person.login}/{service.id}"


@transaction.atomic
def _log_step(
    actor: Actor, service: Service, person: Person, step: Step, problem: str, now: datetime
) -> None:
    AccessStep.objects.create(
        person=person,
        service=service.id,
        kind=step.kind.value,
        role=step.role or "",
        cause=step.cause.value,
        external_id=step.external_id or "",
        by_hand=False,
        status=AccessStep.Status.FAILED if problem else AccessStep.Status.DONE,
        opened_at=now,
        due_at=now,
        finished_at=now,
        finished_by=actor.login,
        note=problem,
    )
    record(
        actor, f"account.{step.kind.value}{'.failed' if problem else ''}", person.login, now,
        service=service.id, role=step.role, cause=step.cause.value,
        **({"problem": problem} if problem else {}),
    )  # fmt: skip
    if problem or person.has_left(now):
        return
    if step.kind is StepKind.CREATE:
        tell(DESK_CHANNEL, f"Створено запис {person.login} у «{service.name}».", now)
        if service.connector != "mattermost":
            text = f"У «{service.name}» ({service.url}) для вас створено запис {person.login}. "
            text += "Перший пароль чекає в службі доступів, його видно один раз."
            tell(person.login, text, now)


def reset_password(
    actor: Actor,
    company: Company,
    service_id: str,
    login: str,
    connector: ServiceConnector,
    envelopes: EnvelopeStore,
    now: datetime,
) -> Envelope:
    """Give somebody who is locked out a new first password, without the operator seeing it."""
    need_operator(actor)
    service = service_of(company, service_id)
    account = (
        KnownAccount.objects.select_related("person")
        .filter(service=service.id, person__login=login, active=True)
        .first()
    )
    if account is None or account.person is None:
        raise NotFound("Активного запису цієї людини в сервісі немає.")
    if account.person.has_left(now):
        raise DeskError("Ця людина більше не працює.")
    with only_one(f"accounts {service.id}"):
        password = new_password()
        envelope = seal(company, service, envelopes, account.person, password, now)
        try:
            connector.set_first_password(account.external_id, password)
        except OutsideError:
            discard(service, envelopes, account.person)
            raise
    record(actor, "account.password_reset", login, now, service=service.id)
    tell(login, f"Новий пароль до «{service.name}» чекає в службі доступів.", now)
    return envelope


# --- services without an API


def plan_by_hand(actor: Actor, company: Company, service_id: str, now: datetime) -> Outcome:
    """The same comparison against the last known list; the steps become tasks for a person."""
    need_operator(actor)
    service = service_of(company, service_id)
    accounts = [
        Account(one.external_id, one.login, one.email, one.role or None, one.active, one.last_seen)
        for one in KnownAccount.objects.filter(service=service.id)
    ]
    comparison = _compare(company, service, accounts, now)
    outcome = Outcome(service.id, findings=_report(service, comparison.findings, now))
    people = _people_by_login(step.login for step in comparison.steps)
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
            _finish(task, AccessStep.Status.DROPPED, actor, "більше не потрібно", now)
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


def _finish(task: AccessStep, status: str, actor: Actor, note: str, now: datetime) -> None:
    task.status = status
    task.finished_at = now
    task.finished_by = actor.login
    task.note = note
    task.save(update_fields=["status", "finished_at", "finished_by", "note"])
    record(
        actor, f"task.{status}", task.person.login, now,
        service=task.service, kind=task.kind, role=task.role,
    )  # fmt: skip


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
    _finish(task, AccessStep.Status.DONE, actor, note.strip(), now)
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
    return plan_by_hand(actor, company, service_id, now)


def close_found_account(
    actor: Actor,
    company: Company,
    finding_id: int,
    connector: ServiceConnector | None,
    now: datetime,
) -> Finding:
    """Settle a finding by taking away what nobody approved."""
    need_operator(actor)
    finding = findings.open_one(finding_id)
    if finding.kind not in ACCOUNT_FINDINGS.values():
        raise DeskError("Ця знахідка не про обліковий запис.")
    service = service_of(company, finding.service)
    if connector is None:
        raise DeskError("Закрийте запис у сервісі вручну й завантажте новий список користувачів.")
    account = KnownAccount.objects.filter(service=service.id, login=finding.subject).first()
    if account is None:
        raise NotFound("Цього запису в сервісі вже немає.")
    with only_one(f"accounts {service.id}"):
        role = wanted_roles(company, service.id, now).get(account.login)
        if finding.kind == Finding.Kind.ROLE_RAISED and role:
            connector.set_role(account.external_id, role)
        else:
            connector.disable(account.external_id)
    action = "role_returned" if finding.kind == Finding.Kind.ROLE_RAISED and role else "disabled"
    record(
        actor, f"account.{action}", account.login, now,
        service=service.id, cause=Cause.DECIDED.value, finding=finding.pk,
    )  # fmt: skip
    return findings.close(actor, finding, "закрито доступ, якого ніхто не погоджував", now)
