"""Grants follow the standard and the calendar, and accounts follow the grants."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from accessops.core.access import Account
from accessops.ports import Unavailable
from accessops.registers.models import (
    AccessStep,
    ControlRun,
    Envelope,
    Finding,
    Grant,
    KnownAccount,
)
from accessops.usecases import accounts, by_hand, envelopes, findings, grants
from accessops.usecases.base import RUNNER, Busy, DeskError, NotAllowed, NotFound, lock_key
from accessops.usecases.register_checks import check_registers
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


def test_the_channel_hears_about_a_service_once_and_not_about_every_account(
    settled: World,
) -> None:
    for number in range(8, 20):
        settled.hr.people[f"E{number}"] = hr_row(
            number, f"Нова{chr(1072 + number)} Людина", "Розробка", "Розробник"
        )
    settled.change_hr("E5", last_day=date(2026, 12, 22))
    settled.sync()
    settled.bring_up_to_date()
    settled.reconcile("code")
    (text,) = (text for text in settled.told("#it-desk") if text.startswith("«Код»"))
    assert text.startswith(f"«Код»: закрито 1 ({DEVELOPER}), створено 12 (")
    assert text.endswith(" і ще 2).")


def leave_and_come_back(world: World) -> None:
    """The developer's last day passes, and then the HR table says it was a mistake."""
    world.change_hr("E5", last_day=date(2026, 12, 23))
    world.sync()
    world.later(hours=15)
    world.bring_up_to_date()
    world.reconcile("code")
    world.change_hr("E5", last_day=None)
    world.sync()
    world.bring_up_to_date()


def test_a_reopened_account_gets_a_new_password_and_not_the_old_one(settled: World) -> None:
    external_id = settled.code.account(DEVELOPER).external_id
    old = settled.code.passwords[external_id]
    leave_and_come_back(settled)
    assert settled.reconcile("code").done == [f"enable {DEVELOPER}"]
    assert settled.code.account(DEVELOPER).active
    envelope = Envelope.objects.get(person__login=DEVELOPER, service="code", opened_at__isnull=True)
    password = envelopes.open_envelope(
        settled.actor(DEVELOPER), settled.company, envelope.pk, settled.envelopes, settled.now
    )
    assert password == settled.code.passwords[external_id] != old


def test_an_account_that_did_not_reopen_leaves_no_envelope(settled: World) -> None:
    leave_and_come_back(settled)
    settled.code.refuses_to_enable = True
    outcome = settled.reconcile("code")
    assert (outcome.done, outcome.failed) == ([], [f"enable {DEVELOPER}"])
    assert not settled.code.account(DEVELOPER).active
    assert not Envelope.objects.filter(person__login=DEVELOPER, service="code").exists()
    assert f"{DEVELOPER}/code" not in settled.envelopes.paths()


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
        outcome = by_hand.plan(operator, settled.company, "crm", settled.now)
        assert outcome.waiting == 1
    task = AccessStep.objects.get(service="crm")
    assert (task.person.login, task.kind, task.role) == (SELLER, "create", "manager")
    assert task.by_hand


def test_a_finished_task_is_believed_until_the_list_says_otherwise(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    by_hand.plan(operator, settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm")
    by_hand.finish_task(operator, settled.company, task.pk, "запрошено", settled.now)
    assert KnownAccount.objects.get(service="crm").confirmed is False
    assert by_hand.plan(operator, settled.company, "crm", settled.now).waiting == 0

    someone_else = Account("ann", "ann", "ann@else.example", "manager", active=True)
    outcome = by_hand.import_list(operator, settled.company, "crm", [someone_else], settled.now)
    assert (outcome.waiting, outcome.findings) == (1, 1)
    assert any(f"не так: {SELLER}" in text for text in settled.told("#it-desk"))


def test_a_task_that_is_no_longer_needed_is_dropped(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    by_hand.plan(operator, settled.company, "crm", settled.now)
    settled.change_hr("E7", department="ІТ", position="Інженер")
    settled.sync()
    settled.bring_up_to_date()
    by_hand.plan(operator, settled.company, "crm", settled.now)
    assert AccessStep.objects.get(service="crm").status == "dropped"


def test_a_leavers_task_is_urgent(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    seller = Account("m", SELLER, "mariia.prodazh@test.example", "manager", active=True)
    by_hand.import_list(operator, settled.company, "crm", [seller], settled.now)
    settled.change_hr("E7", last_day=date(2026, 12, 22))
    settled.sync()
    settled.bring_up_to_date()
    by_hand.plan(operator, settled.company, "crm", settled.now)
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
        by_hand.import_list(settled.actor(OPERATOR), settled.company, service, listed, settled.now)


# --- giving access back


def test_a_list_waits_for_the_people_it_is_compared_with(empty: None, tmp_path: Path) -> None:
    world = World(tmp_path)
    listed = [Account("1", SELLER, "", "manager", active=True)]
    with pytest.raises(DeskError, match="Кадрову таблицю ще не прочитано"):
        by_hand.import_list(RUNNER, world.company, "crm", listed, world.now)


def test_a_new_list_settles_the_old_one_at_once(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    check_registers(RUNNER, settled.company, settled.runbooks, settled.now)
    old = Finding.objects.get(kind="list_old")
    seller = Account("m", SELLER, "", "manager", active=True)
    by_hand.import_list(operator, settled.company, "crm", [seller], settled.now)
    old.refresh_from_db()
    assert old.status == "closed"
    assert ControlRun.objects.get(control="seats").outcome == "asked", "the costs are counted anew"


def test_an_account_made_before_its_owner_was_hired_finds_them(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    early = Account("n", "n.nova", "Nina.Nova@test.example", "manager", active=True)
    outcome = by_hand.import_list(operator, settled.company, "crm", [early], settled.now)
    assert outcome.findings == 1, "nobody knows whose it is"
    settled.hr.people["E9"] = hr_row(9, "Ніна Нова", "Продажі", "Менеджер", "E1")
    settled.sync()
    settled.bring_up_to_date()
    assert KnownAccount.objects.get(login="n.nova").person == settled.person("nina.nova")
    assert by_hand.plan(operator, settled.company, "crm", settled.now).findings == 0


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


def test_an_envelope_closes_again_when_the_store_does_not_answer(
    settled: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    envelope = Envelope.objects.get(person__login=DEVELOPER, service="code")
    developer = settled.actor(DEVELOPER)

    def down(path: str) -> str:
        raise Unavailable("openbao: no answer")

    with monkeypatch.context() as broken:
        broken.setattr(settled.envelopes, "take", down)
        with pytest.raises(Unavailable):
            envelopes.open_envelope(
                developer, settled.company, envelope.pk, settled.envelopes, settled.now
            )
    assert envelope in envelopes.waiting_for(developer, settled.now)
    assert settled.journal("envelope.not_shown") == [DEVELOPER]
    password = envelopes.open_envelope(
        developer, settled.company, envelope.pk, settled.envelopes, settled.now
    )
    assert password == settled.code.passwords[settled.code.account(DEVELOPER).external_id]


def test_a_password_sealed_meanwhile_is_the_one_that_waits(
    settled: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner may set a new password exactly while the old envelope is being opened."""
    old = Envelope.objects.get(person__login=DEVELOPER, service="code")
    developer = settled.actor(DEVELOPER)
    code = next(one for one in settled.company.services if one.id == "code")

    def slow_and_down(path: str) -> str:
        envelopes.seal(settled.company, code, settled.envelopes, old.person, "newer", settled.now)
        raise Unavailable("openbao: no answer")

    with monkeypatch.context() as broken:
        broken.setattr(settled.envelopes, "take", slow_and_down)
        with pytest.raises(Unavailable):
            envelopes.open_envelope(
                developer, settled.company, old.pk, settled.envelopes, settled.now
            )
    waiting = [
        one for one in envelopes.waiting_for(developer, settled.now) if one.service == "code"
    ]
    assert [one.pk != old.pk for one in waiting] == [True]


def test_a_password_that_the_store_has_lost_is_said_to_be_lost(settled: World) -> None:
    envelope = Envelope.objects.get(person__login=DEVELOPER, service="code")
    settled.envelopes.discard(f"{DEVELOPER}/code")
    with pytest.raises(DeskError, match="Цього пароля вже немає"):
        envelopes.open_envelope(
            settled.actor(DEVELOPER), settled.company, envelope.pk, settled.envelopes, settled.now
        )
    assert envelope not in envelopes.waiting_for(settled.actor(DEVELOPER), settled.now)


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


# --- the password that opens the desk itself


def test_an_operator_hands_over_only_the_sign_in_password(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    waiting = {one.person.login: one for one in envelopes.to_hand_over(
        operator, settled.company, settled.now
    )}  # fmt: skip
    password = envelopes.hand_over(
        operator, settled.company, waiting[DEVELOPER].pk, settled.envelopes, settled.now
    )
    assert password == settled.login.passwords[settled.login.account(DEVELOPER).external_id]
    assert settled.journal("envelope.handed_over") == [DEVELOPER]

    other = Envelope.objects.get(person__login=DEVELOPER, service="code")
    with pytest.raises(NotAllowed, match="бачить сама"):
        envelopes.hand_over(operator, settled.company, other.pk, settled.envelopes, settled.now)
    with pytest.raises(NotAllowed, match="лише оператор"):
        envelopes.hand_over(
            settled.actor(DEVELOPER), settled.company, waiting[SELLER].pk, settled.envelopes,
            settled.now,
        )  # fmt: skip


def test_who_is_told_about_a_first_password(world: World) -> None:
    world.bring_up_to_date()
    world.reconcile("login")
    world.reconcile("code")
    assert not [text for text in world.told(DEVELOPER) if "login.test.example" in text]
    assert any("Передайте petro.rozrobnyk" in text for text in world.told("#it-desk"))
    assert any("чекає в службі доступів" in text for text in world.told(DEVELOPER))
