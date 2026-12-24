"""Bring the accounts of a service to what the register says, and report the rest."""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial

from django.db import transaction

from accessops.company import Company, Service
from accessops.core import access as rules
from accessops.core.access import Account, Cause, Step, StepKind
from accessops.ports import (
    EnvelopeStore,
    Full,
    NewAccount,
    OutsideError,
    ServiceConnector,
    Unavailable,
)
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
from accessops.usecases.credentials import CLOSING, door_closed
from accessops.usecases.envelopes import announce, discard, new_password, seal
from accessops.usecases.grants import explained_roles, wanted_roles

ACCOUNT_FINDINGS = {
    rules.FindingKind.UNKNOWN_ACCOUNT: Finding.Kind.UNKNOWN_ACCOUNT,
    rules.FindingKind.NOT_APPROVED: Finding.Kind.NOT_APPROVED,
    rules.FindingKind.ROLE_RAISED: Finding.Kind.ROLE_RAISED,
    rules.FindingKind.SECOND_ACCOUNT: Finding.Kind.SECOND_ACCOUNT,
}
# Closing comes first, and what gives more rights comes last.
ORDER = [StepKind.DISABLE, StepKind.SET_ROLE, StepKind.ENABLE, StepKind.CREATE]
NEEDS_ROOM = {StepKind.ENABLE, StepKind.CREATE}
# One bad answer can be about one account. This many in a row are about the service.
SILENT_AFTER = 3
SAID = {
    StepKind.DISABLE: "закрито",
    StepKind.SET_ROLE: "змінено роль",
    StepKind.ENABLE: "знову відкрито",
    StepKind.CREATE: "створено",
}


@dataclass(slots=True)
class Outcome:
    service: str
    done: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    waiting: int = 0  # tasks for a person
    held_back: int = 0  # closures that need a confirmation
    no_room: list[str] = field(default_factory=list)  # logins it has no place for
    left_undone: int = 0  # not even tried, because the service stopped answering
    findings: int = 0

    @property
    def needs_a_person(self) -> bool:
        return bool(
            self.failed or self.waiting or self.held_back or self.no_room or self.left_undone
            or self.findings
        )  # fmt: skip

    @property
    def problem(self) -> str:
        """What went wrong, in one line however many it was."""
        parts = [some(self.failed)] if self.failed else []
        if self.left_undone:
            parts.append(f"без відповіді кілька разів поспіль, лишилося {self.left_undone}")
        return "; ".join(parts)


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
        comparison = compare(company, service, accounts, now)
        remember(service, accounts, comparison.owners, now)
        outcome = Outcome(service.id)
        outcome.findings = report(service, comparison.findings, now)
        steps, outcome.held_back = _hold_mass_closing(
            company, service, comparison.steps, accounts, confirmed, now
        )
        do = partial(_perform, company, service, connector, envelopes)
        settled = _settle(actor, company, service, steps, do, outcome, now)
        if settled:
            tell(DESK_CHANNEL, f"«{service.name}»: {_in_words(settled)}.", now)
        if outcome.left_undone:
            return outcome
        _report_no_room(service, outcome.no_room, now)
        if steps:
            # What the pages show is what the service answers now, not what we meant to do.
            remember(service, connector.accounts(), comparison.owners, now)
        return outcome


def _settle(
    actor: Actor,
    company: Company,
    service: Service,
    steps: Sequence[Step],
    do: Callable[[Person, Step, datetime], None],
    outcome: Outcome,
    now: datetime,
) -> list[Step]:
    """Do the steps, write down how each went, and return those that went well.

    One refusal stops nothing else. But a service that is full would refuse everybody who comes
    after, and with one that is silent each of them would wait for the whole timeout.
    """
    people = people_by_login(step.login for step in steps)
    settled: list[Step] = []
    silent = 0
    for number, step in enumerate(sorted(steps, key=lambda step: ORDER.index(step.kind)), 1):
        if outcome.no_room and step.kind in NEEDS_ROOM:
            outcome.no_room.append(step.login)
            continue
        person = people[step.login]
        try:
            do(person, step, now)
        except Full:
            outcome.no_room.append(step.login)
            continue
        except OutsideError as error:
            silent = silent + 1 if isinstance(error, Unavailable) else 0
            _log_failure(actor, service, person, step, str(error), now)
            outcome.failed.append(f"{step.kind.value} {step.login}")
        else:
            silent = 0
            _log_success(actor, company, service, person, step, now)
            outcome.done.append(f"{step.kind.value} {step.login}")
            settled.append(step)
        if silent == SILENT_AFTER:
            outcome.left_undone = len(steps) - number
            break
    return settled


def _report_no_room(service: Service, waiting: Sequence[str], now: datetime) -> None:
    text = f"«{service.name}» більше нікого не приймає. Без запису {len(waiting)}: {some(waiting)}."
    seen = [findings.Seen(Finding.Kind.SERVICE_FULL, service.id, service.id, text)]
    findings.sync({Finding.Kind.SERVICE_FULL}, service.id, seen if waiting else [], now)


def compare(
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
        failed=_failed(service.id),
    )


def _failed(service_id: str) -> Mapping[str, Mapping[StepKind, datetime]]:
    """Login -> what was tried here and has not worked since, with the last time."""
    steps = AccessStep.objects.filter(service=service_id, by_hand=False)
    troubled = steps.filter(status=AccessStep.Status.FAILED).values("person")
    failed: dict[str, dict[StepKind, datetime]] = defaultdict(dict)
    story = steps.filter(person__in=troubled).order_by("finished_at", "id")
    for login, kind, status, at in story.values_list(
        "person__login", "kind", "status", "finished_at"
    ):
        # An account that was not made counts as one that was not opened: it may exist now.
        what = StepKind.ENABLE if kind == StepKind.CREATE else StepKind(kind)
        if status == AccessStep.Status.FAILED:
            failed[login][what] = at  # type: ignore[assignment]  # only what is open has no end
        elif failed[login].get(what) != at:
            # At the same moment it may have worked for one of their accounts and not for another.
            failed[login].pop(what, None)
    # An operator may have given them a password in the meantime.
    given = Envelope.objects.filter(service=service_id, person__login__in=list(failed))
    for login, sealed_at in given.values_list("person__login", "sealed_at"):
        if StepKind.ENABLE in failed[login] and sealed_at > failed[login][StepKind.ENABLE]:
            del failed[login][StepKind.ENABLE]
    return failed


def people_by_login(logins: Iterable[str]) -> dict[str, Person]:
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
    people = people_by_login(owners.values())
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


def report(service: Service, found: Collection[rules.Finding], now: datetime) -> int:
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
    held = 0 if allowed or confirmed else len(closing)
    text = f"{held} з {active} записів треба закрити одночасно. Чекаємо на підтвердження."
    seen = [findings.Seen(Finding.Kind.CLOSURES_HELD, service.id, service.id, text)] if held else []
    findings.sync({Finding.Kind.CLOSURES_HELD}, service.id, seen, now)
    if held:
        steps = [step for step in steps if step.kind is not StepKind.DISABLE]
    return list(steps), held


def _perform(
    company: Company,
    service: Service,
    connector: ServiceConnector,
    envelopes: EnvelopeStore,
    person: Person,
    step: Step,
    now: datetime,
) -> None:
    match step.kind:
        case StepKind.CREATE:
            _create(company, service, connector, envelopes, person, step, now)
        case StepKind.ENABLE:
            _open_again(company, service, connector, envelopes, person, step, now)
        case StepKind.SET_ROLE:
            connector.set_role(step.external_id or "", step.role or "")
        case StepKind.DISABLE:
            connector.disable(step.external_id or "")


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


def _open_again(
    company: Company,
    service: Service,
    connector: ServiceConnector,
    envelopes: EnvelopeStore,
    person: Person,
    step: Step,
    now: datetime,
) -> None:
    """The password from before does not come back to life together with the account."""
    password = new_password()
    seal(company, service, envelopes, person, password, now)
    try:
        connector.set_first_password(step.external_id or "", password)
        connector.enable(step.external_id or "")
    except OutsideError:
        discard(service, envelopes, person)
        raise


@transaction.atomic
def _log_success(
    actor: Actor, company: Company, service: Service, person: Person, step: Step, now: datetime
) -> None:
    _new_step(actor, service, person, step, AccessStep.Status.DONE, "", now).save()
    record(
        actor, f"account.{step.kind.value}", person.login, now,
        service=service.id, role=step.role, cause=step.cause.value,
    )  # fmt: skip
    if step.kind.value in CLOSING:
        door_closed(company, service.id, now)
    elif not person.has_left(now):
        announce(company, service, person, now)


@transaction.atomic
def _log_failure(
    actor: Actor, service: Service, person: Person, step: Step, problem: str, now: datetime
) -> None:
    """The same refusal every half an hour is one story with a last page, not a new one."""
    this = _new_step(actor, service, person, step, AccessStep.Status.FAILED, problem, now)
    last = (
        AccessStep.objects.filter(person=person, service=service.id, kind=this.kind)
        .order_by("-finished_at", "-id")
        .first()
    )
    same = ("status", "role", "cause", "external_id", "note")
    if last is not None and all(getattr(last, name) == getattr(this, name) for name in same):
        last.finished_at = now
        last.save(update_fields=["finished_at"])
        return
    this.save()
    record(
        actor, f"account.{step.kind.value}.failed", person.login, now,
        service=service.id, role=step.role, cause=step.cause.value, problem=problem,
    )  # fmt: skip


def _new_step(
    actor: Actor,
    service: Service,
    person: Person,
    step: Step,
    status: str,
    note: str,
    now: datetime,
) -> AccessStep:
    return AccessStep(
        person=person,
        service=service.id,
        kind=step.kind.value,
        role=step.role or "",
        cause=step.cause.value,
        external_id=step.external_id or "",
        by_hand=False,
        status=status,
        opened_at=now,
        due_at=now,
        finished_at=now,
        finished_by=actor.login,
        note=note,
    )


def some(names: Sequence[str], many: int = 10) -> str:
    """`a, b, c і ще 5`: of a long list only the beginning."""
    more = f" і ще {len(names) - many}" if len(names) > many else ""
    return f"{', '.join(names[:many])}{more}"


def _in_words(steps: Sequence[Step]) -> str:
    """`закрито 1 (c), створено 2 (a, b)`; of a long list only the first names."""
    parts = []
    for kind in ORDER:
        logins = [step.login for step in steps if step.kind is kind]
        if logins:
            parts.append(f"{SAID[kind]} {len(logins)} ({some(logins)})")
    return ", ".join(parts)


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
    announce(company, service, account.person, now)
    return envelope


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
