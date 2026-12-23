"""Grants follow the standard and the calendar, and accounts follow the grants."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from accessops.core.access import Account
from accessops.registers.models import (
    AccessStep,
    Envelope,
    Finding,
    Grant,
    KnownAccount,
)
from accessops.usecases import accounts, envelopes, findings, grants
from accessops.usecases.base import Busy, DeskError, NotAllowed, NotFound, lock_key
from tests.world import (
    DEVELOPER,
    OPERATOR,
    OWNER,
    SECURITY,
    SELLER,
    World,
    another_connection,
    hr_row,
    logins,
)

# --- grants


def test_the_standard_gives_what_everyone_the_team_and_the_position_get(settled: World) -> None:
    assert settled.roles(DEVELOPER) == {"login:employee", "chat:member", "code:developer"}
    assert settled.roles(OPERATOR) == {"login:employee", "login:operator", "chat:member"}


def test_a_newcomer_gets_access_a_day_early_and_not_sooner(settled: World) -> None:
    settled.hr.people["E8"] = replace(
        hr_row(8, "Нова Людина", "Розробка", "Розробник"), start_date=date(2026, 12, 25)
    )
    settled.sync()
    settled.bring_up_to_date()
    assert settled.roles("nova.liudyna") == set()
    settled.later(hours=14)  # the 24th has begun in Kyiv
    settled.bring_up_to_date()
    assert "code:developer" in settled.roles("nova.liudyna")


def test_a_move_closes_the_old_teams_access_and_opens_the_new(settled: World) -> None:
    settled.change_hr("E5", department="Продажі", position="Менеджер")
    settled.sync()
    settled.bring_up_to_date()
    assert settled.roles(DEVELOPER) == {"login:employee", "chat:member", "crm:manager"}
    closed = Grant.objects.get(person__login=DEVELOPER, service="code")
    assert closed.closed_because == "за чинним стандартом не належить"


def test_everything_closes_when_a_person_leaves(settled: World) -> None:
    settled.change_hr("E5", last_day=date(2026, 12, 23))
    settled.sync()
    settled.later(hours=8)
    settled.bring_up_to_date()
    assert settled.roles(DEVELOPER) == set()
    assert Grant.objects.filter(person__login=DEVELOPER, closed_at__isnull=False).count() == 3


def test_a_second_run_opens_nothing_twice(settled: World) -> None:
    assert settled.bring_up_to_date() == {"opened": 0, "closed": 0}


# --- accounts


def test_accounts_are_created_with_a_password_that_only_the_envelope_has(settled: World) -> None:
    assert logins(settled.code.accounts()) == {"desk", OWNER, "dmytro.zastupnyi", DEVELOPER}
    account = settled.code.account(DEVELOPER)
    assert account.role == "developer"
    assert settled.envelopes.paths().count(f"{DEVELOPER}/code") == 1
    everything = str(list(AccessStep.objects.values())) + str(list(Envelope.objects.values()))
    assert settled.code.passwords[account.external_id] not in everything


def test_a_leavers_account_closes_with_its_sessions_and_tokens(settled: World) -> None:
    account = settled.code.account(DEVELOPER)
    settled.code.sign_in(account.external_id, settled.now)
    settled.code.tokens["personal"] = account.external_id
    settled.change_hr("E5", last_day=date(2026, 12, 23))
    settled.sync()
    settled.later(hours=8)
    settled.bring_up_to_date()
    outcome = settled.reconcile("code")
    assert outcome.done == [f"disable {DEVELOPER}"]
    assert not settled.code.account(DEVELOPER).active
    assert settled.code.sessions == set()
    assert settled.code.tokens == {}
    assert KnownAccount.objects.get(service="code", login=DEVELOPER).active is False


def test_an_account_that_nobody_knows_is_a_finding_and_stays_open(settled: World) -> None:
    settled.code.add_by_hand(Account("x", "contractor", "c@else.example", "admin", active=True))
    outcome = settled.reconcile("code")
    assert (outcome.done, outcome.findings) == ([], 1)
    finding = Finding.objects.get(kind="unknown_account")
    assert (
        finding.detail == "Запис contractor (адміністратор) не належить нікому з кадрової таблиці."
    )
    assert settled.code.account("contractor").active


def test_the_register_lists_the_robots_so_they_are_no_finding(settled: World) -> None:
    assert not Finding.objects.filter(subject="desk").exists()


def test_a_finding_closes_by_itself_when_its_reason_is_gone(settled: World) -> None:
    settled.code.add_by_hand(Account("x", "contractor", "c@else.example", "admin", active=True))
    settled.reconcile("code")
    settled.code.disable("x")
    settled.reconcile("code")
    finding = Finding.objects.get(subject="contractor")
    assert (finding.status, finding.comment) == ("closed", "зникло")


def test_rights_raised_past_the_desk_are_a_finding_until_somebody_settles_it(
    settled: World,
) -> None:
    account = settled.code.account(DEVELOPER)
    settled.code.set_role(account.external_id, "admin")
    settled.reconcile("code")
    finding = Finding.objects.get(kind="role_raised")
    assert settled.code.account(DEVELOPER).role == "admin"
    accounts.close_found_account(
        settled.actor(OPERATOR), settled.company, finding.pk, settled.code, settled.now
    )
    assert settled.code.account(DEVELOPER).role == "developer"
    assert settled.code.account(DEVELOPER).active
    finding.refresh_from_db()
    assert (finding.status, finding.decided_by) == ("closed", OPERATOR)


def test_an_accepted_finding_stays_quiet_until_its_date_and_then_opens_again(
    settled: World,
) -> None:
    settled.code.add_by_hand(Account("x", "contractor", "c@else.example", "admin", active=True))
    settled.reconcile("code")
    finding = Finding.objects.get(subject="contractor")
    findings.accept(
        settled.actor(OPERATOR), settled.company, finding.pk, "аудитор до березня", settled.now
    )
    assert settled.reconcile("code").findings == 0
    settled.later(days=91)
    assert settled.reconcile("code").findings == 1
    finding.refresh_from_db()
    assert (finding.status, finding.accepted_until) == ("open", None)


def test_accepting_a_finding_needs_a_reason(settled: World) -> None:
    settled.code.add_by_hand(Account("x", "contractor", "c@else.example", "admin", active=True))
    settled.reconcile("code")
    with pytest.raises(DeskError, match="Напишіть, чому"):
        findings.accept(
            settled.actor(OPERATOR), settled.company, Finding.objects.get().pk, "", settled.now
        )


def test_closing_many_accounts_at_once_waits_for_a_person(settled: World) -> None:
    Grant.objects.filter(service="code").update(
        closed_at=settled.now, closed_because="хтось помилився в стандарті"
    )
    outcome = settled.reconcile("code")
    assert (outcome.done, outcome.held_back) == ([], 3)
    assert settled.code.account(DEVELOPER).active
    assert Finding.objects.get().kind == "closures_held"
    outcome = settled.reconcile("code", confirmed=True)
    assert len(outcome.done) == 3
    assert not Finding.objects.exclude(status="closed").exists()


def test_an_account_under_another_login_is_recognised_by_its_address(world: World) -> None:
    world.bring_up_to_date()
    his = Account("x", "petro", "PETRO.rozrobnyk@test.example", "developer", active=True)
    world.code.add_by_hand(his)
    assert f"create {DEVELOPER}" not in world.reconcile("code").done
    assert KnownAccount.objects.get(login="petro").person == world.person(DEVELOPER)


def test_a_refused_creation_is_recorded_and_leaves_no_envelope(world: World) -> None:
    world.bring_up_to_date()
    world.code.refuses_new = True
    outcome = world.reconcile("code")
    assert f"create {DEVELOPER}" in outcome.failed
    assert not [path for path in world.envelopes.paths() if path.endswith("/code")]
    assert not Envelope.objects.filter(service="code").exists()
    assert "exists" in AccessStep.objects.filter(status="failed")[0].note


def test_the_next_run_repeats_what_failed(world: World) -> None:
    world.bring_up_to_date()
    world.code.refuses_new = True
    world.reconcile("code")
    world.code.refuses_new = False
    assert len(world.reconcile("code").done) == 3


def test_two_runs_on_one_service_do_not_overlap(settled: World) -> None:
    with another_connection() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [lock_key("accounts code")])
        with pytest.raises(Busy, match="інший запуск"):
            settled.reconcile("code")
        # Closing the session would free it too, only a moment later than this test looks.
        cursor.execute("SELECT pg_advisory_unlock(%s)", [lock_key("accounts code")])
    assert settled.reconcile("code").done == []


# --- services without an API


def test_work_by_hand_becomes_a_task_and_the_same_task_is_not_opened_twice(
    settled: World,
) -> None:
    operator = settled.actor(OPERATOR)
    for _ in range(2):
        outcome = accounts.plan_by_hand(operator, settled.company, "crm", settled.now)
        assert outcome.waiting == 1
    task = AccessStep.objects.get(service="crm")
    assert (task.person.login, task.kind, task.role) == (SELLER, "create", "manager")
    assert task.by_hand


def test_a_finished_task_is_believed_until_the_list_says_otherwise(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    accounts.plan_by_hand(operator, settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm")
    accounts.finish_task(operator, settled.company, task.pk, "запрошено", settled.now)
    assert KnownAccount.objects.get(service="crm").confirmed is False
    assert accounts.plan_by_hand(operator, settled.company, "crm", settled.now).waiting == 0

    someone_else = Account("ann", "ann", "ann@else.example", "manager", active=True)
    outcome = accounts.import_list(operator, settled.company, "crm", [someone_else], settled.now)
    assert (outcome.waiting, outcome.findings) == (1, 1)
    assert any(f"не так: {SELLER}" in text for text in settled.told("#it-desk"))


def test_a_task_that_is_no_longer_needed_is_dropped(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    accounts.plan_by_hand(operator, settled.company, "crm", settled.now)
    settled.change_hr("E7", department="ІТ", position="Інженер")
    settled.sync()
    settled.bring_up_to_date()
    accounts.plan_by_hand(operator, settled.company, "crm", settled.now)
    assert AccessStep.objects.get(service="crm").status == "dropped"


def test_a_leavers_task_is_urgent(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    seller = Account("m", SELLER, "mariia.prodazh@test.example", "manager", active=True)
    accounts.import_list(operator, settled.company, "crm", [seller], settled.now)
    settled.change_hr("E7", last_day=date(2026, 12, 22))
    settled.sync()
    settled.bring_up_to_date()
    accounts.plan_by_hand(operator, settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm", kind="disable")
    assert task.cause == "left"
    assert task.due_at - task.opened_at == timedelta(hours=2)


@pytest.mark.parametrize(
    ("service", "listed", "message"),
    [
        ("code", [Account("1", "a", "a@x.example", None, active=True)], "читає сама"),
        ("crm", [], "немає жодного запису"),
        ("crm", [Account("1", "a", "a@x.example", "king", active=True)], "немає ролей: king"),
    ],
)
def test_a_list_that_makes_no_sense_is_refused(
    settled: World, service: str, listed: list[Account], message: str
) -> None:
    with pytest.raises(DeskError, match=message):
        accounts.import_list(settled.actor(OPERATOR), settled.company, service, listed, settled.now)


# --- giving access back


def test_access_from_the_standard_is_not_given_back(settled: World) -> None:
    grant = Grant.objects.get(person__login=DEVELOPER, service="code")
    with pytest.raises(NotAllowed, match="стандарт посади"):
        grants.give_back(
            settled.actor(DEVELOPER), settled.company, grant.pk, "не треба", settled.now
        )


def test_somebody_elses_grant_does_not_exist_for_a_stranger(settled: World) -> None:
    grant = Grant.objects.get(person__login=DEVELOPER, service="code")
    with pytest.raises(NotFound, match="Такого відкритого доступу немає"):
        grants.give_back(settled.actor(SELLER), settled.company, grant.pk, "бо", settled.now)


# --- first passwords


def test_an_envelope_opens_once_and_only_for_its_owner(settled: World) -> None:
    envelope = Envelope.objects.get(person__login=DEVELOPER, service="code")
    with pytest.raises(NotFound):
        envelopes.open_envelope(
            settled.actor(OPERATOR), settled.company, envelope.pk, settled.envelopes, settled.now
        )
    developer = settled.actor(DEVELOPER)
    assert envelope in envelopes.waiting_for(developer, settled.now)
    password = envelopes.open_envelope(
        developer, settled.company, envelope.pk, settled.envelopes, settled.now
    )
    assert password == settled.code.passwords[settled.code.account(DEVELOPER).external_id]
    with pytest.raises(NotFound, match="вже відкрили"):
        envelopes.open_envelope(
            developer, settled.company, envelope.pk, settled.envelopes, settled.now
        )


def test_an_expired_envelope_does_not_open(settled: World) -> None:
    envelope = Envelope.objects.get(person__login=DEVELOPER, service="code")
    settled.later(hours=25)
    with pytest.raises(DeskError, match="Строк конверта минув"):
        envelopes.open_envelope(
            settled.actor(DEVELOPER), settled.company, envelope.pk, settled.envelopes, settled.now
        )


def test_a_new_password_replaces_the_unopened_envelope(settled: World) -> None:
    old = settled.code.passwords[settled.code.account(DEVELOPER).external_id]
    envelope = accounts.reset_password(
        settled.actor(OPERATOR), settled.company, "code", DEVELOPER,
        settled.code, settled.envelopes, settled.now,
    )  # fmt: skip
    password = envelopes.open_envelope(
        settled.actor(DEVELOPER), settled.company, envelope.pk, settled.envelopes, settled.now
    )
    assert password != old
    assert Envelope.objects.filter(person__login=DEVELOPER, service="code").count() == 1


def test_a_password_is_not_reset_for_somebody_without_an_account(settled: World) -> None:
    with pytest.raises(NotFound, match="Активного запису"):
        accounts.reset_password(
            settled.actor(OPERATOR), settled.company, "code", SECURITY,
            settled.code, settled.envelopes, settled.now,
        )  # fmt: skip
