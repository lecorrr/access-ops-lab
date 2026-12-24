"""The first line: one incident for one alert, an answer in time, and a written explanation."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from pytest_django import DjangoAssertNumQueries

from accessops.core.triage import Severity
from accessops.registers.models import Incident
from accessops.usecases import by_hand, incidents, requests, upkeep
from accessops.usecases.base import DeskError, NotAllowed, NotFound
from accessops.usecases.incidents import Alert
from accessops.usecases.requests import Ask
from tests.world import DEPUTY, DEVELOPER, OPERATOR, OWNER, SECURITY, World


def alert(
    severity: Severity = Severity.WARNING, firing: bool = True, service: str = "code"
) -> Alert:
    return Alert(
        "f1", "DiskAlmostFull", firing, severity, service,
        "На диску лишилося 8%.", "Подивіться, що виросло: du -xh /", "general",
    )  # fmt: skip


@pytest.fixture
def incident(settled: World) -> Incident:
    incidents.receive(settled.company, [alert()], settled.now)
    return Incident.objects.get()


def test_the_same_alert_again_is_the_same_incident(settled: World, incident: Incident) -> None:
    assert incidents.receive(settled.company, [alert()], settled.now) == 0
    assert Incident.objects.count() == 1


def test_the_desk_hears_what_to_do_first_and_by_when(settled: World, incident: Incident) -> None:
    text = settled.told("#it-desk")[0]
    assert "Перший крок: Подивіться, що виросло: du -xh /" in text
    assert "Відповісти до 23.12.2026 14:00." in text
    assert settled.told(DEPUTY) == []


def test_a_critical_alert_at_night_wakes_the_engineer_on_call(settled: World) -> None:
    settled.now = datetime(2026, 12, 23, 23, 0, tzinfo=UTC)
    incidents.receive(settled.company, [alert(Severity.CRITICAL)], settled.now)
    incident = Incident.objects.get()
    assert incident.escalated_to == DEPUTY
    assert incident.respond_by == settled.now + timedelta(minutes=15)
    assert "Вам передано інцидент" in settled.told(DEPUTY)[0]


def test_an_alert_that_goes_and_comes_back_is_noted(settled: World, incident: Incident) -> None:
    incidents.receive(settled.company, [alert(firing=False)], settled.now)
    incident.refresh_from_db()
    assert incident.calmed_at == settled.now
    assert incident.closed_at is None  # somebody still has to say what it was
    incidents.receive(settled.company, [alert()], settled.now)
    incident.refresh_from_db()
    assert incident.calmed_at is None
    assert [note.text for note in incident.notes.all()] == [
        "Сповіщення зникло.", "Сповіщення повернулося.",
    ]  # fmt: skip


def test_a_calm_alert_that_nobody_knew_opens_nothing(settled: World) -> None:
    incidents.receive(settled.company, [alert(firing=False)], settled.now)
    assert not Incident.objects.exists()


def test_an_alert_about_something_outside_the_register_still_counts(settled: World) -> None:
    incidents.receive(settled.company, [alert(service="who-knows")], settled.now)
    assert Incident.objects.get().service == ""


def test_an_alert_without_a_runbook_gets_the_one_of_its_service(settled: World) -> None:
    incidents.receive(settled.company, [replace(alert(), runbook="")], settled.now)
    assert Incident.objects.get().runbook == settled.company.service("code").runbook


# --- the monitoring itself


def beat(world: World) -> None:
    watchdog = replace(alert(Severity.INFO), name="Watchdog", fingerprint="always")
    assert incidents.receive(world.company, [watchdog], world.now) == 0


def minutes_pass(world: World, minutes: int) -> None:
    world.later(minutes=minutes)
    incidents.notice_silence(world.company, world.now)


def test_monitoring_that_speaks_up_is_not_an_incident(settled: World) -> None:
    for _ in range(4):
        beat(settled)
        minutes_pass(settled, 15)
    assert not Incident.objects.exists()


def test_monitoring_that_went_silent_is_an_incident(settled: World) -> None:
    beat(settled)
    heard = settled.now
    minutes_pass(settled, 16)
    minutes_pass(settled, 1)
    silence = Incident.objects.get()
    assert silence.severity == "critical"
    assert f"мовчить з {heard.astimezone(settled.company.about.timezone):%d.%m.%Y %H:%M}" in (
        silence.summary
    )
    beat(settled)
    minutes_pass(settled, 1)
    silence.refresh_from_db()
    assert silence.calmed_at == settled.now


def test_monitoring_that_was_never_connected_is_an_incident_too(settled: World) -> None:
    minutes_pass(settled, 0)
    minutes_pass(settled, 14)
    assert not Incident.objects.exists()
    minutes_pass(settled, 2)
    assert Incident.objects.get().alert == "MonitoringSilent"


def test_one_silence_is_one_incident_and_the_next_silence_another(settled: World) -> None:
    beat(settled)
    minutes_pass(settled, 16)
    incidents.close_incident(
        settled.actor(OPERATOR), Incident.objects.get().pk, "Оновлюємо Prometheus.", settled.now
    )
    minutes_pass(settled, 10)
    assert Incident.objects.count() == 1, "whoever closed it knows that it is still silent"
    beat(settled)
    minutes_pass(settled, 16)
    assert Incident.objects.count() == 2


def test_an_incident_is_taken_by_one_person(settled: World, incident: Incident) -> None:
    operator = settled.actor(OPERATOR)
    incidents.take(operator, incident.pk, settled.now)
    settled.later(minutes=5)
    again = incidents.take(operator, incident.pk, settled.now)
    assert again.taken_at == incident.opened_at  # taking it twice does not move the time


def test_only_the_desk_takes_incidents(settled: World, incident: Incident) -> None:
    with pytest.raises(NotAllowed):
        incidents.take(settled.actor(DEVELOPER), incident.pk, settled.now)


def test_an_unanswered_incident_goes_to_the_engineer_on_call_by_itself(
    settled: World, incident: Incident
) -> None:
    assert incidents.escalate_unanswered(settled.company, incident.respond_by) == 0
    late = incident.respond_by + timedelta(seconds=1)
    assert incidents.escalate_unanswered(settled.company, late) == 1
    assert incidents.escalate_unanswered(settled.company, late) == 0
    incident.refresh_from_db()
    assert incident.escalated_to == DEPUTY


def test_a_taken_incident_is_passed_to_the_owner_of_the_service(
    settled: World, incident: Incident
) -> None:
    operator = settled.actor(OPERATOR)
    incidents.take(operator, incident.pk, settled.now)
    with pytest.raises(DeskError, match="що вже перевірено"):
        incidents.escalate(operator, settled.company, incident.pk, " ", settled.now)
    incidents.escalate(operator, settled.company, incident.pk, "журнал чистий", settled.now)
    assert "журнал чистий" in settled.told(OWNER)[-1]
    note = incident.notes.latest("at", "pk")
    assert note.text == "Передано другій лінії, це Олена Власна: журнал чистий"
    with pytest.raises(DeskError, match=f"Уже передано: {OWNER}"):
        incidents.escalate(operator, settled.company, incident.pk, "ще раз", settled.now)


def test_an_incident_closes_only_with_an_explanation(settled: World, incident: Incident) -> None:
    operator = settled.actor(OPERATOR)
    with pytest.raises(DeskError, match="що це було"):
        incidents.close_incident(operator, incident.pk, "", settled.now)
    incidents.close_incident(operator, incident.pk, "журнали nginx без ротації", settled.now)
    with pytest.raises(DeskError, match="уже закрито"):
        incidents.add_note(operator, incident.pk, "пізно", settled.now)
    # The next one with the same fingerprint is a new incident.
    assert incidents.receive(settled.company, [alert()], settled.now) == 1


def test_a_note_needs_an_incident_and_a_text(settled: World, incident: Incident) -> None:
    operator = settled.actor(OPERATOR)
    with pytest.raises(NotFound):
        incidents.add_note(operator, incident.pk + 1, "текст", settled.now)
    with pytest.raises(DeskError, match="порожня"):
        incidents.add_note(operator, incident.pk, "  ", settled.now)


# --- when everything fails at once


def flood(count: int, name: str = "DiskAlmostFull", severity: Severity = Severity.WARNING,
          service: str = "code") -> list[Alert]:  # fmt: skip
    one = replace(alert(severity, service=service), name=name)
    return [replace(one, fingerprint=f"{name}-{service}-{number}") for number in range(count)]


def test_a_flood_is_an_incident_each_and_one_message(settled: World) -> None:
    alerts = [*flood(30), *flood(12, "CodeDown", Severity.CRITICAL)]
    assert incidents.receive(settled.company, alerts, settled.now) == 42
    assert Incident.objects.count() == 42
    (text,) = settled.told("#it-desk")
    first = Incident.objects.filter(alert="CodeDown").earliest("pk")
    assert text.startswith(
        "Одразу 42\xa0інциденти: DiskAlmostFull 30, CodeDown 12. "
        f"Почніть із №{first.pk}: На диску лишилося 8%. Перший крок: "
    )


def test_a_few_alerts_are_told_one_by_one(settled: World) -> None:
    incidents.receive(settled.company, flood(incidents.MANY), settled.now)
    assert len(settled.told("#it-desk")) == incidents.MANY


def test_a_flood_at_night_wakes_the_engineer_on_call_once(settled: World) -> None:
    settled.now = datetime(2026, 12, 23, 23, 0, tzinfo=UTC)
    incidents.receive(settled.company, flood(30, severity=Severity.CRITICAL), settled.now)
    assert settled.told(DEPUTY) == [
        "Вам передано 30\xa0інцидентів: DiskAlmostFull 30 (критичний інцидент поза зміною)"
    ]
    assert Incident.objects.filter(escalated_to=DEPUTY).count() == 30


def test_a_flood_that_nobody_answers_goes_to_the_engineer_on_call_in_one_message(
    settled: World,
) -> None:
    incidents.receive(settled.company, flood(30), settled.now)
    late = Incident.objects.latest("respond_by").respond_by + timedelta(seconds=1)
    assert incidents.escalate_unanswered(settled.company, late) == 30
    assert settled.told(DEPUTY) == [
        "Вам передано 30\xa0інцидентів: DiskAlmostFull 30 (ніхто не відповів вчасно)"
    ]


def test_the_last_word_about_an_alert_is_the_one_that_counts(settled: World) -> None:
    """One report can hold the same alert twice."""
    fires, calms = alert(), alert(firing=False)
    assert incidents.receive(settled.company, [fires, fires], settled.now) == 1
    incidents.receive(settled.company, [fires, calms], settled.now)
    assert Incident.objects.get().calmed_at == settled.now


def test_a_report_of_known_alerts_is_one_question(
    settled: World, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    alerts = flood(200)
    incidents.receive(settled.company, alerts, settled.now)
    with django_assert_num_queries(3):  # that question, and the savepoint around it
        assert incidents.receive(settled.company, alerts, settled.now) == 0


def test_a_flood_is_one_line_for_whoever_took_it(settled: World) -> None:
    incidents.receive(settled.company, [*flood(30), *flood(3, "CodeDown")], settled.now)
    incidents.take(settled.actor(OPERATOR), Incident.objects.earliest("pk").pk, settled.now)
    shown = [(one.incident.alert, one.incident.taken_by, one.count) for one in incidents.troubles()]
    me = settled.person(OPERATOR)
    assert sorted(shown, key=str) == sorted(
        [("DiskAlmostFull", me, 1), ("DiskAlmostFull", None, 29), *[("CodeDown", None, 1)] * 3],
        key=str,
    )
    state = incidents.shift(settled.company, settled.now)
    assert state.incidents == 33
    text = incidents.handover_text(settled.company, state, settled.now)
    assert text.count("На диску лишилося 8%. (ніхто не взяв), і ще 28 таких самих") == 1
    assert len(text.splitlines()) == 6


def test_a_flood_is_taken_and_closed_in_one_go(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    incidents.receive(settled.company, [*flood(30), *flood(1, service="chat")], settled.now)
    first, second, *_ = Incident.objects.filter(service="code").order_by("pk")
    Incident.objects.filter(pk=second.pk).update(
        taken_by=settled.person(OWNER), taken_at=settled.now
    )
    incidents.take(operator, first.pk, settled.now, with_alike=True)
    assert Incident.objects.filter(taken_by=settled.person(OPERATOR)).count() == 29
    second.refresh_from_db()
    assert second.taken_by == settled.person(OWNER), "somebody else is already on it"

    incidents.close_incident(operator, first.pk, "Скінчилося місце.", settled.now, with_alike=True)
    assert Incident.objects.get(closed_at=None).service == "chat"
    assert set(Incident.objects.exclude(closed_at=None).values_list("what_it_was", flat=True)) == {
        "Скінчилося місце."
    }
    assert len(settled.journal("incident.closed")) == 30


def test_one_of_many_can_be_closed_alone(settled: World) -> None:
    incidents.receive(settled.company, flood(30), settled.now)
    first = Incident.objects.earliest("pk")
    assert incidents.alike(first) == 29
    incidents.close_incident(settled.actor(OPERATOR), first.pk, "Цей диск мій.", settled.now)
    assert Incident.objects.filter(closed_at=None).count() == 29


# --- the end of a shift


def test_a_quiet_shift_says_so(settled: World) -> None:
    state = incidents.hand_over(settled.actor(OPERATOR), settled.company, settled.now)
    assert state.is_quiet
    assert settled.told("#it-desk")[-1].endswith("Нічого відкритого.")


def test_the_next_shift_sees_that_an_alert_is_gone_and_nobody_closed_it(
    settled: World, incident: Incident
) -> None:
    incidents.receive(settled.company, [alert(firing=False)], settled.now)
    incidents.hand_over(settled.actor(OPERATOR), settled.company, settled.now)
    assert settled.told("#it-desk")[-1].splitlines()[1] == (
        f"- Інцидент №{incident.pk}: На диску лишилося 8%. "
        "(ніхто не взяв; сповіщення вже зникло, лишилося закрити)"
    )


def test_the_next_shift_reads_everything_that_is_open(settled: World, incident: Incident) -> None:
    operator = settled.actor(OPERATOR)
    incidents.take(operator, incident.pk, settled.now)
    requests.ask_for_access(
        settled.actor(DEVELOPER), settled.company, DEVELOPER, Ask("code", "admin", 2, "х"),
        settled.now,
    )  # fmt: skip
    by_hand.plan(operator, settled.company, "crm", settled.now)
    settled.domains.ends["test.example"] = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    del settled.certificates.facts["www.test.example"]
    upkeep.collect_deadlines(
        operator, settled.company, settled.certificates, settled.domains, settled.now
    )
    settled.later(days=1, hours=1)
    incidents.hand_over(operator, settled.company, settled.now)
    text = settled.told("#it-desk")[-1]
    assert text.splitlines() == [
        "**Підсумок зміни, 24.12.2026 11:00**",
        f"- Інцидент №{incident.pk}: На диску лишилося 8%. (Ірина Оператор)",
        "- Заявки чекають: 1, прострочено: 1",
        "- Зробити вручну: 1",
        "- Строк: test.example — 28.12.2026",
        "- Строк: www.test.example — www.test.example:443 does not answer",
    ]


def test_security_reads_the_registers_and_changes_nothing(settled: World) -> None:
    auditor = settled.actor(SECURITY)
    assert auditor.is_auditor
    assert auditor.may_read_registers
    with pytest.raises(NotAllowed):
        incidents.hand_over(auditor, settled.company, settled.now)


def test_a_last_day_is_not_a_reason_to_lose_an_incident(settled: World, incident: Incident) -> None:
    incidents.take(settled.actor(OPERATOR), incident.pk, settled.now)
    settled.change_hr("E6", last_day=date(2026, 12, 22))
    settled.sync()
    incident.refresh_from_db()
    assert incident.taken_by == settled.person(OPERATOR)
