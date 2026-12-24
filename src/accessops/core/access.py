"""Who should have an account and with what role, compared with what a service really has.

The comparison only proposes a change it can explain: an open grant, a grant that has closed,
or a person who left. Everything else it finds is handed to a person as a finding.
"""

import math
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class StepKind(StrEnum):
    CREATE = "create"
    ENABLE = "enable"
    SET_ROLE = "set_role"
    DISABLE = "disable"


class Cause(StrEnum):
    GRANTED = "granted"
    GRANT_CLOSED = "grant_closed"
    LEFT = "left"
    DECIDED = "decided"  # a person closed a finding this way


class FindingKind(StrEnum):
    UNKNOWN_ACCOUNT = "unknown_account"
    NOT_APPROVED = "not_approved"
    ROLE_RAISED = "role_raised"
    SECOND_ACCOUNT = "second_account"


@dataclass(frozen=True, slots=True, order=True)
class Entitlement:
    service: str
    role: str


@dataclass(frozen=True, slots=True)
class Standards:
    """The access that comes with working here, with a department and with a position."""

    everyone: frozenset[Entitlement]
    departments: Mapping[str, frozenset[Entitlement]]
    positions: Mapping[str, frozenset[Entitlement]]

    def entitlements(self, department: str, position: str) -> frozenset[Entitlement]:
        return (
            self.everyone
            | self.departments.get(department, frozenset())
            | self.positions.get(position, frozenset())
        )


@dataclass(frozen=True, slots=True)
class Person:
    login: str
    email: str
    has_left: bool = False


@dataclass(frozen=True, slots=True)
class Account:
    """An account as the service reports it. `role` is None when it holds none that we list."""

    external_id: str
    login: str
    email: str
    role: str | None
    active: bool
    last_seen: datetime | None = None


@dataclass(frozen=True, slots=True)
class Step:
    kind: StepKind
    login: str
    cause: Cause
    role: str | None = None
    external_id: str | None = None


@dataclass(frozen=True, slots=True)
class Finding:
    kind: FindingKind
    account: Account
    login: str | None  # the person it belongs to, when there is one


@dataclass(frozen=True, slots=True)
class Comparison:
    steps: tuple[Step, ...]
    findings: tuple[Finding, ...]
    owners: Mapping[str, str]  # external id -> login of the person


@dataclass(frozen=True, slots=True)
class ClosureLimit:
    """How many accounts one run may close without a person confirming it."""

    always_allowed: int
    share: float

    def allows(self, closing: int, active: int) -> bool:
        return closing <= max(self.always_allowed, math.floor(active * self.share))


def highest_role(ranked: Sequence[str], held: Iterable[str]) -> str | None:
    """The strongest of the roles held; `ranked` goes from the weakest to the strongest."""
    held = set(held)
    if unknown := held - set(ranked):
        raise ValueError(f"roles that the service does not have: {', '.join(sorted(unknown))}")
    return next((role for role in reversed(ranked) if role in held), None)


def owners_of(accounts: Iterable[Account], people: Iterable[Person]) -> dict[str, str]:
    """Match accounts to people by login, and by email where the login says nothing."""
    logins = {person.login: person.login for person in people}
    emails = {person.email.casefold(): person.login for person in people}
    owners = {}
    for account in accounts:
        owner = logins.get(account.login) or emails.get(account.email.casefold())
        if owner:
            owners[account.external_id] = owner
    return owners


def compare(
    *,
    ranked: Sequence[str],
    wanted: Mapping[str, str],
    explained: Mapping[str, Collection[str]],
    accounts: Sequence[Account],
    people: Collection[Person],
    robots: Collection[str],
    failed: Mapping[str, Mapping[StepKind, datetime]],
) -> Comparison:
    """Compare one service with the register.

    `ranked`: the service's roles, weakest first. `wanted`: login -> role that is open now.
    `explained`: login -> every role this person was ever granted here, closed ones included.
    `robots`: logins of service accounts that the register lists.
    `failed`: login -> what was tried here and has not worked since, with the last time.

    What failed is done again even when the account looks right. A service can do what it was
    asked and lose the answer, and a list of accounts does not show what is still missing then:
    a password that reached its owner, the end of sessions and tokens, the second factor.
    """
    owners = owners_of(accounts, people)
    of_person: dict[str, list[Account]] = defaultdict(list)
    findings: list[Finding] = []
    for account in accounts:
        owner = owners.get(account.external_id)
        if owner:
            of_person[owner].append(account)
        elif account.active and account.login not in robots:
            findings.append(Finding(FindingKind.UNKNOWN_ACCOUNT, account, None))

    steps: list[Step] = []
    for person in sorted(people, key=lambda person: person.login):
        # The account that carries the person's own login is the one the desk looks after.
        own = sorted(of_person[person.login], key=lambda account: account.login != person.login)
        unsure = failed.get(person.login, {})
        if person.has_left:
            steps += [
                _close(person, account, Cause.LEFT)
                for account in own
                if account.active or StepKind.DISABLE in unsure
            ]
            continue
        findings += [
            Finding(FindingKind.SECOND_ACCOUNT, account, person.login)
            for account in own[1:]
            if account.active
        ]
        more_steps, more_findings = _settle(
            person,
            own[0] if own else None,
            wanted.get(person.login),
            explained.get(person.login, ()),
            ranked,
            unsure,
        )
        steps += more_steps
        findings += more_findings
    return Comparison(tuple(steps), tuple(findings), owners)


def _close(person: Person, account: Account, cause: Cause) -> Step:
    return Step(StepKind.DISABLE, person.login, cause, external_id=account.external_id)


def _unused_since(account: Account, moment: datetime) -> bool:
    return account.last_seen is None or account.last_seen < moment


def _settle_without_a_role(
    person: Person,
    account: Account | None,
    explained: Collection[str],
    unsure: Mapping[StepKind, datetime],
) -> tuple[list[Step], list[Finding]]:
    """Nothing is open for this person here: close what the desk once opened, report the rest."""
    if account is None:
        return [], []
    closing = [_close(person, account, Cause.GRANT_CLOSED)]
    if not account.active:
        return (closing if StepKind.DISABLE in unsure else []), []
    if explained and (account.role is None or account.role in explained):
        return closing, []
    return [], [Finding(FindingKind.NOT_APPROVED, account, person.login)]


def _settle(
    person: Person,
    account: Account | None,
    role: str | None,
    explained: Collection[str],
    ranked: Sequence[str],
    unsure: Mapping[StepKind, datetime],
) -> tuple[list[Step], list[Finding]]:
    """Bring one person's account to the role that is open now, as far as it can be explained."""
    if role is None:
        return _settle_without_a_role(person, account, explained, unsure)
    if account is None:
        return [Step(StepKind.CREATE, person.login, Cause.GRANTED, role)], []

    steps = []
    # Whoever has come in since knows a password, and does not need another one.
    opened_in_vain = unsure.get(StepKind.ENABLE)
    if not account.active or (opened_in_vain and _unused_since(account, opened_in_vain)):
        steps.append(Step(StepKind.ENABLE, person.login, Cause.GRANTED, role, account.external_id))
    if account.role != role or StepKind.SET_ROLE in unsure:
        raised = account.role is not None and ranked.index(account.role) > ranked.index(role)
        if account.active and raised and account.role not in explained:
            return steps, [Finding(FindingKind.ROLE_RAISED, account, person.login)]
        cause = Cause.GRANT_CLOSED if raised else Cause.GRANTED
        steps.append(Step(StepKind.SET_ROLE, person.login, cause, role, account.external_id))
    return steps, []
