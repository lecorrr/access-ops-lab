"""The first line: one incident for one alert, an answer in time, and a written explanation."""

from datetime import UTC, date, datetime, timedelta

import pytest

from accessops.core.triage import Severity
from accessops.registers.models import Incident
from accessops.usecases import accounts, incidents, requests, upkeep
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


# --- the end of a shift


def test_a_quiet_shift_says_so(settled: World) -> None:
    state = incidents.hand_over(settled.actor(OPERATOR), settled.company, settled.now)
    assert state.is_quiet
    assert settled.told("#it-desk")[-1].endswith("Нічого відкритого.")


def test_the_next_shift_reads_everything_that_is_open(settled: World, incident: Incident) -> None:
    operator = settled.actor(OPERATOR)
    incidents.take(operator, incident.pk, settled.now)
    requests.ask_for_access(
        settled.actor(DEVELOPER), settled.company, DEVELOPER, Ask("code", "admin", 2, "х"),
        settled.now,
    )  # fmt: skip
    accounts.plan_by_hand(operator, settled.company, "crm", settled.now)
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
