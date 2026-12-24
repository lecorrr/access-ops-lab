"""A service that is full, that falls silent in the middle of the work, or that says no for ever."""

from collections import Counter
from dataclasses import replace

import pytest

from accessops.ports import NewAccount, Unavailable
from accessops.registers.models import AccessStep, ControlRun, Envelope, Finding, JournalEntry
from accessops.usecases import accounts, envelopes
from tests.world import DEPUTY, DEVELOPER, OPERATOR, OWNER, World, hr_row

NAMES = ("Адам", "Богдан", "Віра", "Галина", "Данило", "Емма")


@pytest.fixture
def growing(settled: World) -> World:
    """Six developers start today, and their accounts are still to be made."""
    for number, name in enumerate(NAMES, start=50):
        settled.hr.people[f"E{number}"] = hr_row(
            number, f"{name} Новий", "Розробка", "Розробник", "E1"
        )
    settled.sync()
    settled.bring_up_to_date()
    return settled


def written(world: World) -> tuple[int, int]:
    """How many rows the comparisons have left behind."""
    return AccessStep.objects.count(), JournalEntry.objects.count()


def active(world: World) -> int:
    return sum(account.active for account in world.code.accounts())


def test_a_full_service_is_one_finding_until_there_is_room(growing: World) -> None:
    growing.code.places = active(growing) + 2
    first = growing.reconcile("code")
    assert (len(first.done), first.failed, len(first.no_room)) == (2, [], 4)
    assert first.needs_a_person
    full = Finding.objects.get(kind="service_full")
    waiting = ", ".join(first.no_room)
    assert full.detail == f"«Код» більше нікого не приймає. Без запису 4: {waiting}."
    assert growing.told("#it-desk").count(f"Знахідка: {full.detail}") == 1

    growing.code.places = None
    growing.later(hours=1)
    assert len(growing.reconcile("code").done) == 4
    full.refresh_from_db()
    assert full.status == "closed"


def test_a_full_service_is_asked_once_and_not_about_everybody(
    growing: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    growing.code.places = active(growing)
    asked: list[str] = []
    create = growing.code.create

    def counted(who: NewAccount, role: str, first_password: str) -> str:
        asked.append(who.login)
        return create(who, role, first_password)

    monkeypatch.setattr(growing.code, "create", counted)
    assert len(growing.reconcile("code").no_room) == 6
    assert len(asked) == 1


def test_whoever_leaves_a_full_service_makes_room_for_the_next_one(growing: World) -> None:
    growing.code.places = active(growing)
    growing.change_hr("E5", last_day=growing.now.date().replace(day=22))
    growing.sync()
    outcome = growing.reconcile("code")
    assert [one.split()[0] for one in outcome.done] == ["disable", "create"]
    assert not growing.code.account(DEVELOPER).active
    assert len(outcome.no_room) == 5


def test_the_same_refusal_every_hour_is_written_down_once(growing: World) -> None:
    growing.code.refuses_new = True
    growing.reconcile("code")
    before = written(growing)
    for _ in range(5):
        growing.later(hours=1)
        assert len(growing.reconcile("code").failed) == 6
    assert written(growing) == before
    failed = AccessStep.objects.filter(status="failed")
    assert {one.finished_at for one in failed} == {growing.now}  # when it last said no
    assert {one.opened_at for one in failed} != {growing.now}  # and since when it does


def test_another_refusal_is_another_story(growing: World) -> None:
    growing.code.refuses_new = True
    growing.reconcile("code")
    before = AccessStep.objects.filter(status="failed").count()
    growing.code.refuses_new = False
    growing.code.answers_left = 1  # the list of accounts, and nothing after it
    growing.reconcile("code")
    assert AccessStep.objects.filter(status="failed").count() > before


def test_a_service_that_falls_silent_is_not_asked_about_everybody(growing: World) -> None:
    """Every question to it costs the whole timeout, and other services wait for their turn."""
    growing.code.answers_left = 3  # the list of accounts and two newcomers
    outcome = growing.reconcile("code")
    assert (len(outcome.done), len(outcome.failed), outcome.left_undone) == (2, 3, 1)
    assert outcome.problem.endswith("без відповіді кілька разів поспіль, лишилося 1")

    growing.code.answers_left = None
    assert len(growing.reconcile("code").done) == 4


def password_told_to(world: World, login: str) -> str:
    """What their envelope says."""
    envelope = Envelope.objects.get(person__login=login, service="code", opened_at=None)
    return envelopes.open_envelope(
        world.actor(login), world.company, envelope.pk, world.envelopes, world.now
    )


def test_an_account_whose_answer_was_lost_still_gets_a_password_that_its_owner_learns(
    growing: World,
) -> None:
    """The service made it, the desk heard nothing, and the list of accounts looks as it should."""
    growing.code.loses_answers = True
    lost = [one.split()[1] for one in growing.reconcile("code").failed]
    assert len(lost) == 3
    assert not Envelope.objects.filter(person__login__in=lost, service="code").exists()

    growing.code.loses_answers = False
    growing.later(minutes=30)
    done = growing.reconcile("code").done
    assert Counter(one.split()[0] for one in done) == {"enable": 3, "create": 3}
    for login in lost:
        assert password_told_to(growing, login) == growing.code.passwords[
            growing.code.account(login).external_id
        ]  # fmt: skip
    growing.later(minutes=30)
    assert growing.reconcile("code").done == []


def test_a_password_that_an_operator_gave_in_the_meantime_is_not_replaced(growing: World) -> None:
    growing.code.loses_answers = True
    login = growing.reconcile("code").failed[0].split()[1]
    growing.code.loses_answers = False
    growing.code.refuses_to_enable = growing.code.refuses_new = True
    growing.later(minutes=30)
    growing.reconcile("code")
    growing.code.refuses_to_enable = growing.code.refuses_new = False
    accounts.reset_password(
        growing.actor(OPERATOR), growing.company, "code", login,
        growing.code, growing.envelopes, growing.later(minutes=1),
    )  # fmt: skip
    growing.later(minutes=30)
    assert f"enable {login}" not in growing.reconcile("code").done
    account = growing.code.account(login)
    assert password_told_to(growing, login) == growing.code.passwords[account.external_id]


def test_a_failure_that_repeats_counts_from_its_last_time(growing: World) -> None:
    """It is written down once and its end moves on, past whatever went well in between."""
    growing.code.loses_answers = True
    login = growing.reconcile("code").failed[0].split()[1]
    growing.code.loses_answers = False
    growing.later(minutes=30)
    assert f"enable {login}" in growing.reconcile("code").done

    growing.code.delete_by_hand(growing.code.account(login).external_id)
    growing.code.loses_answers = True
    growing.later(minutes=30)
    assert growing.reconcile("code").failed == [f"create {login}"]
    assert (
        AccessStep.objects.filter(person__login=login, service="code", kind="create").count() == 1
    )

    growing.code.loses_answers = False
    growing.later(minutes=30)
    assert growing.reconcile("code").done == [f"enable {login}"]
    account = growing.code.account(login)
    assert password_told_to(growing, login) == growing.code.passwords[account.external_id]


def test_whoever_got_the_last_place_of_a_full_service_keeps_it(growing: World) -> None:
    growing.code.places = active(growing) + 1
    growing.code.loses_answers = True
    first = growing.reconcile("code")
    assert (len(first.failed), len(first.no_room)) == (1, 5)
    growing.code.loses_answers = False
    growing.later(minutes=30)
    second = growing.reconcile("code")
    assert second.done == [first.failed[0].replace("create", "enable")]
    assert second.no_room == first.no_room


@pytest.mark.parametrize("lost", [DEVELOPER, "second"])
def test_an_account_that_closed_well_does_not_speak_for_the_other_one(
    settled: World, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """Two accounts of one person, closed at the same moment, and one answer lost."""
    mine = settled.code.account(DEVELOPER)
    settled.code.add_by_hand(replace(mine, external_id="id-second", login="second"))
    settled.code.tokens = {DEVELOPER: mine.external_id, "second": "id-second"}
    settled.change_hr("E5", last_day=settled.now.date().replace(day=22))
    settled.sync()
    disable = settled.code.disable

    def loses_one_answer(external_id: str) -> None:
        settled.code.loses_answers = external_id == settled.code.account(lost).external_id
        try:
            disable(external_id)
        finally:
            settled.code.loses_answers = False

    with monkeypatch.context() as patched:
        patched.setattr(settled.code, "disable", loses_one_answer)
        assert len(settled.reconcile("code").failed) == 1
    assert list(settled.code.tokens) == [lost]
    settled.later(minutes=30)
    settled.reconcile("code")
    assert not settled.code.tokens
    settled.later(minutes=30)
    assert settled.reconcile("code").done == []


def test_a_closing_whose_answer_was_lost_is_seen_through_to_its_end(settled: World) -> None:
    """The account is closed, and the token still works for whoever opens it again."""
    external_id = settled.code.account(DEVELOPER).external_id
    settled.code.tokens["ci"] = external_id
    settled.change_hr("E5", last_day=settled.now.date().replace(day=22))
    settled.sync()
    settled.code.loses_answers = True
    assert settled.reconcile("code").failed == [f"disable {DEVELOPER}"]
    assert not settled.code.account(DEVELOPER).active
    assert "ci" in settled.code.tokens

    asked = ControlRun.objects.filter(control="credentials", outcome=ControlRun.Outcome.ASKED)
    assert not asked.exists()

    settled.code.loses_answers = False
    settled.later(minutes=30)
    assert settled.reconcile("code").done == [f"disable {DEVELOPER}"]
    assert "ci" not in settled.code.tokens
    # And now the desk looks which passwords this person knew from there.
    assert asked.exists()
    settled.later(minutes=30)
    assert settled.reconcile("code").done == []


def test_one_account_that_breaks_a_service_does_not_keep_the_others_open(
    settled: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    disable = settled.code.disable
    broken = settled.code.account(OWNER).external_id

    def breaks(external_id: str) -> None:
        if external_id == broken:
            raise Unavailable("no answer in 10 seconds")
        disable(external_id)

    monkeypatch.setattr(settled.code, "disable", breaks)
    for employee in ("E1", "E2", "E5"):
        settled.change_hr(employee, last_day=settled.now.date().replace(day=22))
    settled.sync(confirmed=True)
    outcome = settled.reconcile("code", confirmed=True)
    assert outcome.failed == [f"disable {OWNER}"]
    assert not settled.code.account(DEVELOPER).active
    assert not settled.code.account(DEPUTY).active


def test_a_long_list_of_names_is_said_in_short() -> None:
    assert accounts.some(["a", "b", "c"], many=3) == "a, b, c"
    assert accounts.some(["a", "b", "c", "d", "e"], many=3) == "a, b, c і ще 2"
