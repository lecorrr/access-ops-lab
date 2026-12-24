"""Regular duties: each slot once, a second try after a failure, and nothing lost silently."""

from datetime import timedelta

import pytest

from accessops.core.triage import Severity
from accessops.registers.models import ControlRun, Finding, KnownAccount, Notice
from accessops.usecases import by_hand, controls, incidents, notices
from accessops.usecases.base import DeskError, NotAllowed, NotFound, lock_key
from accessops.usecases.controls import Result
from accessops.usecases.duties import duties
from accessops.usecases.incidents import Alert
from tests.world import DEVELOPER, OPERATOR, OWNER, SECURITY, World, another_connection


def test_the_first_start_does_everything_once(world: World) -> None:
    world.run_due()
    runs = {run.control: run for run in ControlRun.objects.filter(slot__isnull=False)}
    assert set(runs) == {control.id for control in world.company.controls}
    assert {name for name, run in runs.items() if run.outcome == "failed"} == set()
    assert runs["people"].summary == "прийшли: 0, змінилися: 0, ідуть: 0, лишаються: 0"
    assert runs["access"].evidence["services"]["code"]["done"] == [
        "create dmytro.zastupnyi", "create olena.vlasna", "create petro.rozrobnyk",
    ]  # fmt: skip
    assert runs["restore-drill"].summary.startswith("Код: збіглося таблиць і файлів: 3, ")
    assert runs["rotation"].evidence["rotated"] == ["code-desk", "chat-desk"]


def test_a_slot_is_done_once(world: World) -> None:
    world.run_due()
    assert world.run_due() == 0
    world.later(minutes=30)
    world.run_due()
    assert ControlRun.objects.filter(control="access", slot__isnull=False).count() == 2
    assert ControlRun.objects.filter(control="people").count() == 1


def test_after_a_stoppage_only_the_latest_slot_is_done(world: World) -> None:
    world.run_due()
    world.later(days=3)
    world.run_due()
    assert ControlRun.objects.filter(control="backup").count() == 2


def test_a_failure_is_tried_again_after_a_while_but_not_for_ever(world: World) -> None:
    world.run_due()
    world.later(minutes=30)
    world.code.is_down = True
    world.run_due()
    run = world.last_run("access")
    assert (run.outcome, run.attempts) == ("failed", 1)
    assert run.evidence["failed"] == ["code: the service does not answer"]
    assert world.run_due() == 0
    for attempt in (2, 3):
        world.later(minutes=5)
        assert world.run_due() == 1
        run.refresh_from_db()
        assert run.attempts == attempt
    world.later(minutes=5)
    assert world.run_due() == 0


def test_one_service_that_is_down_does_not_keep_a_leaver_in_the_others(world: World) -> None:
    world.run_due()
    del world.hr.people["E5"]
    world.sync()
    world.code.is_down = True
    world.later(minutes=30)
    world.run_due()
    assert not world.login.account(DEVELOPER).active
    assert not world.chat_accounts.account(DEVELOPER).active


def test_a_broken_duty_does_not_stop_the_others(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> Result:
        raise ZeroDivisionError

    table = duties(world.company, world.runbooks, world.outside, world.clock)
    table["people"] = broken
    controls.run_due(world.company, table, world.clock)
    assert world.last_run("people").summary == "неочікувана помилка: ZeroDivisionError"
    assert world.last_run("handover").outcome == "passed"
    assert "a duty broke" in caplog.text


def test_a_run_whose_process_died_is_closed_and_repeated(world: World) -> None:
    slot = world.company.control("backup").when.latest_slot(world.now, world.company.about.week)
    dead = ControlRun.objects.create(
        control="backup", slot=slot, started_at=world.now - timedelta(minutes=10),
        started_by="runner",
    )  # fmt: skip
    world.run_due()
    dead.refresh_from_db()
    assert (dead.outcome, dead.summary) == ("failed", "запуск обірвався")
    world.later(minutes=5)
    world.run_due()
    dead.refresh_from_db()
    assert (dead.outcome, dead.attempts) == ("passed", 2)


def test_a_control_that_another_runner_holds_is_left_to_it(world: World) -> None:
    with another_connection() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [lock_key("control people")])
        world.run_due()
        cursor.execute("SELECT pg_advisory_unlock(%s)", [lock_key("control people")])
    assert not ControlRun.objects.filter(control="people").exists()
    assert ControlRun.objects.filter(control="handover").exists()


def test_an_operator_asks_for_a_run_and_asking_twice_is_one_run(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    first = controls.ask_to_run(operator, settled.company, "backup", settled.now)
    assert controls.ask_to_run(operator, settled.company, "backup", settled.now) == first
    settled.run_due()
    first.refresh_from_db()
    assert (first.outcome, first.started_by) == ("passed", OPERATOR)


@pytest.mark.parametrize(
    ("who", "control", "error"), [(SECURITY, "backup", NotAllowed), (OPERATOR, "nope", NotFound)]
)
def test_not_everybody_may_ask_for_a_run(
    settled: World, who: str, control: str, error: type[DeskError]
) -> None:
    with pytest.raises(error):
        controls.ask_to_run(settled.actor(who), settled.company, control, settled.now)


def test_a_control_is_overdue_when_its_time_and_its_allowance_have_passed(world: World) -> None:
    def overdue() -> set[str]:
        standings = controls.standings(world.company, world.now)
        return {one.control.id for one in standings if one.overdue}

    assert len(overdue()) == 12  # nothing has ever run
    world.run_due()
    assert overdue() == set()
    world.later(hours=2)
    assert overdue() == {"people", "access"}


def test_the_register_and_the_code_name_the_same_duties(world: World) -> None:
    short = world.company.model_copy(update={"controls": world.company.controls[1:]})
    with pytest.raises(DeskError, match="disagree about: people"):
        duties(short, world.runbooks, world.outside, world.clock)


def test_a_password_that_a_leaver_knew_is_replaced_the_same_day(world: World) -> None:
    from accessops.registers.models import Grant

    world.run_due()
    before = world.code_password.password
    Grant.objects.create(
        person=world.person(DEVELOPER), service="code", role="admin", source="standard",
        because="для перевірки", opened_at=world.now, expires_at=world.now + timedelta(hours=1),
    )  # fmt: skip
    world.later(days=1)
    world.run_due()
    world.run_due()
    assert world.last_run("credentials").evidence["rotating_now"] == ["code-desk"]
    assert world.code_password.password != before


# --- the registers themselves


def test_what_quietly_went_out_of_date_becomes_a_finding(settled: World) -> None:
    settled.change_hr("E7", position="Чарівник")
    settled.change_hr("E1", last_day=settled.now.date() - timedelta(days=1))
    settled.sync()
    settled.later(days=200)
    settled.run_due()
    found = {(one.kind, one.subject) for one in Finding.objects.filter(status="open")}
    assert found >= {
        ("owner_left", OWNER),
        ("position_unknown", "mariia.prodazh"),
        ("list_old", "crm"),
        ("runbook_old", "general"),
    }
    assert "власник «Код»" in Finding.objects.get(kind="owner_left").detail


def test_a_fresh_list_settles_the_finding_about_the_old_one(settled: World) -> None:
    from accessops.core.access import Account

    settled.run_due()
    assert Finding.objects.filter(kind="list_old", status="open").exists()
    listed = [Account("1", "mariia.prodazh", "m@test.example", "manager", active=True)]
    by_hand.import_list(settled.actor(OPERATOR), settled.company, "crm", listed, settled.now)
    settled.later(days=1)
    settled.run_due()
    assert not Finding.objects.filter(kind="list_old", status="open").exists()


def test_open_rows_that_lead_nowhere_are_named(settled: World) -> None:
    from accessops.usecases.register_checks import dangling

    assert dangling(settled.company) == []
    without_code = tuple(one for one in settled.company.services if one.id != "code")
    smaller = settled.company.model_copy(update={"services": without_code})
    smaller.__dict__.pop("_by_id", None)
    assert dangling(smaller) == ["доступ веде до code:developer, якого немає в реєстрі"]


def test_open_work_on_what_the_register_no_longer_knows_is_named(settled: World) -> None:
    from accessops.registers.models import AccessStep, Incident, Rotation
    from accessops.usecases.register_checks import dangling

    AccessStep.objects.create(
        person=settled.person(DEVELOPER), service="gone", kind="create", role="x",
        cause="granted", by_hand=True, status="open", opened_at=settled.now,
        due_at=settled.now + timedelta(days=1),
    )  # fmt: skip
    incident = Incident.objects.create(
        fingerprint="f", alert="Old", severity="warning", service="gone", summary="старий",
        opened_at=settled.now, respond_by=settled.now,
    )  # fmt: skip
    Rotation.objects.create(
        credential="gone-desk", reason="too_old", status="running",
        started_at=settled.now, done_by="runner",
    )  # fmt: skip
    ControlRun.objects.create(control="gone", started_at=settled.now, started_by="runner")
    assert set(dangling(settled.company)) == {
        "завдання веде до gone, якого немає в реєстрі",
        "зміна пароля gone-desk триває, а в реєстрі його немає",
        f"інцидент №{incident.pk} веде до gone, якого вже немає",
        "перевірка gone триває, а в реєстрі її немає",
    }


# --- messages


def test_messages_go_out_in_order_and_once(settled: World) -> None:
    from accessops.usecases.base import tell

    tell(OWNER, "перше", settled.now)
    tell("#it-desk", "друге", settled.now)
    assert notices.deliver(settled.chat, settled.now).sent == 2
    assert settled.chat.sent == [(OWNER, "перше"), ("#it-desk", "друге")]
    assert notices.deliver(settled.chat, settled.now).sent == 0


def test_everything_that_waits_for_one_reader_goes_out_in_one_post(settled: World) -> None:
    from accessops.usecases.base import tell

    for to, text in (
        (OWNER, "a"),
        ("#it-desk", "**звіт**\n- 1\n- 2"),
        (OWNER, "b"),
        ("#it-desk", "c"),
    ):
        tell(to, text, settled.now)
    assert notices.deliver(settled.chat, settled.now).sent == 4
    assert settled.chat.sent == [(OWNER, "a\nb"), ("#it-desk", "**звіт**\n- 1\n- 2\n\nc")]
    assert not Notice.objects.filter(sent_at__isnull=True).exists()


def test_a_post_has_a_limit_and_the_rest_follows_in_the_next_one(settled: World) -> None:
    from accessops.usecases.base import tell

    for number in range(5):
        tell(OWNER, str(number), settled.now)
    assert notices.deliver(settled.chat, settled.now, limit=2).sent == 4
    assert notices.deliver(settled.chat, settled.now, limit=2).sent == 1
    assert [text for _, text in settled.chat.sent] == ["0\n1", "2\n3", "4"]


def test_an_incident_does_not_wait_behind_the_other_messages(settled: World) -> None:
    """On the day of a big intake there are minutes of messages to newcomers in front of it."""
    from accessops.usecases.base import tell

    for number in range(30):
        tell(f"new.person{number}", "ваш доступ готовий", settled.now)
    settled.later(minutes=1)
    broken = Alert("f1", "CodeDown", True, Severity.CRITICAL, "code", "Код не відповідає.", "", "")
    incidents.receive(settled.company, [broken], settled.now)
    notices.deliver(settled.chat, settled.now)
    assert [to for to, _ in settled.chat.sent][:2] == ["#it-desk", "new.person0"]


def test_a_message_waits_for_the_chat_and_for_a_newcomers_account(settled: World) -> None:
    from accessops.usecases.base import tell

    settled.chat.unknown.add("new.person")
    tell("new.person", "ваш доступ готовий", settled.now)
    assert notices.deliver(settled.chat, settled.now).failed == 1
    assert notices.deliver(settled.chat, settled.now).failed == 0  # not before its next try
    settled.later(minutes=1)
    settled.chat.unknown.clear()
    assert notices.deliver(settled.chat, settled.now).sent == 1


def test_a_message_that_nobody_could_deliver_is_counted(settled: World) -> None:
    from accessops.usecases.base import tell

    settled.chat.unknown.add("gone.person")
    tell("gone.person", "текст", settled.now)
    for _ in notices.WAITS:
        assert notices.undelivered(settled.now) == 0
        notices.deliver(settled.chat, settled.now)
        settled.later(days=2)
    assert notices.undelivered(settled.now) == 1
    assert Notice.objects.get().problem == "no gone.person in the chat"


def test_what_waited_for_a_broken_chat_goes_out_when_it_is_back(settled: World) -> None:
    from accessops.usecases.base import tell

    settled.chat.is_down = True
    tell(OWNER, "про інцидент", settled.now)
    tell("#it-desk", "теж", settled.now)
    for _ in range(180):  # three hours, asked every minute: one reader is enough to know
        assert notices.deliver(settled.chat, settled.now).failed <= 1
        settled.later(minutes=1)
    assert notices.undelivered(settled.now) == 2  # so there is an alert about it
    settled.chat.is_down = False
    assert notices.deliver(settled.chat, settled.now).sent == 2
    assert notices.undelivered(settled.now) == 0


def test_what_was_seen_is_what_the_pages_show(settled: World) -> None:
    known = KnownAccount.objects.filter(service="code").values_list("login", "role", "active")
    assert ("desk", "admin", True) in set(known)
