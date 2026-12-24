from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from accessops.core.access import (
    Account,
    Cause,
    ClosureLimit,
    Comparison,
    Entitlement,
    Finding,
    FindingKind,
    Person,
    Standards,
    Step,
    StepKind,
    compare,
    highest_role,
)

RANKED = ("member", "maintainer", "admin")
IVAN = Person("ivan.koval", "ivan.koval@dzvin.example")
OLHA = Person("olha.sydor", "olha.sydor@dzvin.example")
NOON = datetime(2026, 12, 23, 12, tzinfo=UTC)


def account(
    login: str = IVAN.login,
    role: str | None = "member",
    active: bool = True,
    email: str = "",
    external_id: str = "",
) -> Account:
    return Account(external_id or f"id-{login}", login, email, role, active)


def look(
    *accounts: Account,
    wanted: dict[str, str] | None = None,
    explained: dict[str, set[str]] | None = None,
    people: tuple[Person, ...] = (IVAN, OLHA),
    robots: tuple[str, ...] = (),
    failed: StepKind | None = None,
) -> Comparison:
    return compare(
        ranked=RANKED,
        wanted=wanted or {},
        explained=explained or {},
        accounts=accounts,
        people=people,
        robots=robots,
        failed={IVAN.login: {failed: NOON}} if failed else {},
    )


def test_standards_add_up_from_everyone_the_department_and_the_position() -> None:
    chat, code, board = (Entitlement(name, "member") for name in ("chat", "code", "board"))
    standards = Standards(
        frozenset({chat}), {"dev": frozenset({code})}, {"lead": frozenset({board})}
    )
    assert standards.entitlements("dev", "lead") == {chat, code, board}
    assert standards.entitlements("sales", "manager") == {chat}


def test_the_strongest_role_wins() -> None:
    assert highest_role(RANKED, ["member", "admin"]) == "admin"
    assert highest_role(RANKED, []) is None
    with pytest.raises(ValueError, match="does not have: guest, owner"):
        highest_role(RANKED, ["owner", "admin", "guest"])


def test_a_grant_without_an_account_creates_one() -> None:
    result = look(wanted={IVAN.login: "member"})
    assert result.steps == (Step(StepKind.CREATE, IVAN.login, Cause.GRANTED, "member"),)
    assert not result.findings


def test_a_disabled_account_is_enabled_and_brought_to_its_role() -> None:
    result = look(account(role="member", active=False), wanted={IVAN.login: "maintainer"})
    known = (IVAN.login, Cause.GRANTED, "maintainer", "id-ivan.koval")
    assert result.steps == (Step(StepKind.ENABLE, *known), Step(StepKind.SET_ROLE, *known))


def test_when_temporary_rights_run_out_the_everyday_role_comes_back() -> None:
    result = look(
        account(role="admin"),
        wanted={IVAN.login: "member"},
        explained={IVAN.login: {"member", "admin"}},
    )
    assert result.steps == (
        Step(StepKind.SET_ROLE, IVAN.login, Cause.GRANT_CLOSED, "member", "id-ivan.koval"),
    )


def test_an_opening_that_failed_is_done_again_even_if_the_account_is_there() -> None:
    known = (IVAN.login, Cause.GRANTED, "member", "id-ivan.koval")
    result = look(account(), wanted={IVAN.login: "member"}, failed=StepKind.ENABLE)
    assert result.steps == (Step(StepKind.ENABLE, *known),)


@pytest.mark.parametrize(("minutes", "again"), [(-1, True), (1, False)])
def test_whoever_has_come_in_since_an_opening_failed_keeps_their_password(
    minutes: int, again: bool
) -> None:
    used = replace(account(), last_seen=NOON + timedelta(minutes=minutes))
    result = look(used, wanted={IVAN.login: "member"}, failed=StepKind.ENABLE)
    assert bool(result.steps) is again


def test_a_role_whose_change_failed_is_set_again_even_if_it_is_there() -> None:
    result = look(account(), wanted={IVAN.login: "member"}, failed=StepKind.SET_ROLE)
    assert [(step.kind, step.role) for step in result.steps] == [(StepKind.SET_ROLE, "member")]


@pytest.mark.parametrize(
    ("person", "cause"), [(IVAN, Cause.GRANT_CLOSED), (replace(IVAN, has_left=True), Cause.LEFT)]
)
def test_a_closing_that_failed_is_done_again_even_if_the_account_looks_closed(
    person: Person, cause: Cause
) -> None:
    closed = account(active=False)
    result = look(closed, people=(person,), failed=StepKind.DISABLE)
    assert result.steps == (Step(StepKind.DISABLE, IVAN.login, cause, external_id="id-ivan.koval"),)
    assert not look(closed, people=(person,)).steps


@pytest.mark.parametrize("explained", [{IVAN.login: {"member"}}, {}])
def test_rights_raised_by_hand_are_reported_and_not_touched(
    explained: dict[str, set[str]],
) -> None:
    raised = account(role="admin")
    result = look(raised, wanted={IVAN.login: "member"}, explained=explained)
    assert not result.steps
    assert result.findings == (Finding(FindingKind.ROLE_RAISED, raised, IVAN.login),)


def test_an_account_without_any_known_role_gets_the_granted_one() -> None:
    result = look(account(role=None), wanted={IVAN.login: "member"})
    assert [(step.kind, step.cause) for step in result.steps] == [
        (StepKind.SET_ROLE, Cause.GRANTED)
    ]


@pytest.mark.parametrize("role", ["member", None])
def test_an_account_is_closed_when_its_grant_has_closed(role: str | None) -> None:
    result = look(account(role=role), explained={IVAN.login: {"member"}})
    assert result.steps == (
        Step(StepKind.DISABLE, IVAN.login, Cause.GRANT_CLOSED, external_id="id-ivan.koval"),
    )


@pytest.mark.parametrize(
    ("role", "explained"), [("member", {}), (None, {}), ("admin", {IVAN.login: {"member"}})]
)
def test_an_account_that_nobody_approved_is_left_to_a_person(
    role: str | None, explained: dict[str, set[str]]
) -> None:
    result = look(account(role=role), explained=explained)
    assert not result.steps
    assert [(finding.kind, finding.login) for finding in result.findings] == [
        (FindingKind.NOT_APPROVED, IVAN.login)
    ]


def test_everything_a_leaver_has_is_closed_even_a_second_account() -> None:
    gone = replace(IVAN, has_left=True)
    second = account("ivan.old", email=IVAN.email, external_id="old")
    disabled = account("ivan.x", email=IVAN.email, external_id="x", active=False)
    result = look(second, account(), disabled, people=(gone,), wanted={IVAN.login: "member"})
    assert [(step.kind, step.external_id, step.cause) for step in result.steps] == [
        (StepKind.DISABLE, "id-ivan.koval", Cause.LEFT),
        (StepKind.DISABLE, "old", Cause.LEFT),
    ]


def test_a_second_account_is_reported_and_the_own_login_is_the_one_looked_after() -> None:
    second = account("ivan.old", role="admin", email=IVAN.email.upper(), external_id="old")
    result = look(second, account(), wanted={IVAN.login: "member"})
    assert not result.steps
    assert result.findings == (Finding(FindingKind.SECOND_ACCOUNT, second, IVAN.login),)
    assert result.owners == {"old": IVAN.login, "id-ivan.koval": IVAN.login}


def test_strangers_are_reported_robots_and_disabled_accounts_are_not() -> None:
    result = look(
        account("contractor"), account("desk", role="admin"), account("old", active=False),
        robots=("desk",),
    )  # fmt: skip
    assert not result.steps
    assert [(finding.kind, finding.account.login) for finding in result.findings] == [
        (FindingKind.UNKNOWN_ACCOUNT, "contractor")
    ]


@pytest.mark.parametrize(
    ("closing", "active", "allowed"),
    [(3, 5, True), (4, 5, False), (8, 40, True), (9, 40, False), (0, 0, True)],
)
def test_one_run_closes_a_few_accounts_or_a_share_of_them(
    closing: int, active: int, allowed: bool
) -> None:
    assert ClosureLimit(always_allowed=3, share=0.2).allows(closing, active) is allowed


# Any mix of people, grants and accounts.
LOGINS = ["a.a", "b.b", "c.c", "d.d"]
ROLES = st.sampled_from(RANKED)
PEOPLE = st.fixed_dictionaries(
    {login: st.sampled_from(["works", "left", "unknown"]) for login in LOGINS}
)
ACCOUNTS = st.lists(
    st.builds(
        lambda number, login, role, active: Account(str(number), login, "", role, active),
        st.integers(0, 10_000), st.sampled_from([*LOGINS, "stranger", "robot"]),
        st.one_of(st.none(), ROLES), st.booleans(),
    ),
    max_size=8, unique_by=(lambda one: one.external_id, lambda one: one.login),
)  # fmt: skip


@given(
    states=PEOPLE,
    accounts=ACCOUNTS,
    wanted=st.dictionaries(st.sampled_from(LOGINS), ROLES),
    extra=st.dictionaries(st.sampled_from(LOGINS), st.sets(ROLES)),
)
def test_after_the_steps_are_done_there_is_nothing_left_to_do(
    states: dict[str, str],
    accounts: list[Account],
    wanted: dict[str, str],
    extra: dict[str, set[str]],
) -> None:
    people = [
        Person(login, f"{login}@x", state == "left")
        for login, state in states.items()
        if state != "unknown"
    ]
    explained = {login: extra.get(login, set()) | {role} for login, role in wanted.items()} | {
        login: roles for login, roles in extra.items() if login not in wanted
    }

    def run(present: list[Account]) -> Comparison:
        return compare(
            ranked=RANKED, wanted=wanted, explained=explained, accounts=present, people=people,
            robots=["robot"], failed={},
        )  # fmt: skip

    first = run(accounts)
    service = {one.external_id: one for one in accounts}
    for step in first.steps:
        if step.kind is StepKind.CREATE:
            service[f"new {step.login}"] = Account(
                f"new {step.login}", step.login, "", step.role, True
            )
            continue
        assert step.external_id is not None
        one = service[step.external_id]
        assert one.login not in ("stranger", "robot")
        match step.kind:
            case StepKind.ENABLE:
                service[one.external_id] = replace(one, active=True)
            case StepKind.SET_ROLE:
                service[one.external_id] = replace(one, role=step.role)
            case StepKind.DISABLE:
                service[one.external_id] = replace(one, active=False)

    second = run(list(service.values()))
    assert second.steps == ()
    assert {(finding.kind, finding.account.login) for finding in second.findings} == {
        (finding.kind, finding.account.login) for finding in first.findings
    }
    left = {login for login, state in states.items() if state == "left"}
    assert not [one for one in service.values() if one.login in left and one.active]
