"""The first line of monitoring: take an alert, act by the runbook, pass on, write down."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q

from accessops.company import Company
from accessops.core.triage import Severity, triage
from accessops.registers.models import (
    AccessRequest,
    AccessStep,
    Beat,
    ControlRun,
    Deadline,
    Finding,
    Incident,
    IncidentNote,
    Person,
)
from accessops.usecases.base import (
    DESK_CHANNEL,
    RUNNER,
    Actor,
    DeskError,
    NotFound,
    day_and_time,
    need_operator,
    need_person,
    record,
    tell,
    tell_all,
)

# The alert that always fires. It proves that the whole way here works, so its silence is news.
WATCHDOG = "Watchdog"
MONITORING = "monitoring"


@dataclass(frozen=True, slots=True)
class Alert:
    """What the monitoring reports, already checked at the door."""

    fingerprint: str
    name: str
    firing: bool
    severity: Severity
    service: str
    summary: str
    first_step: str
    runbook: str


@transaction.atomic
def receive(company: Company, alerts: Iterable[Alert], now: datetime) -> int:
    """Turn alerts into incidents. The same alert again does not make a second one."""
    opened = 0
    for alert in alerts:
        if alert.name == WATCHDOG:
            Beat.objects.update_or_create(name=MONITORING, defaults={"heard_at": now})
            continue
        incident = (
            Incident.objects.select_for_update()
            .filter(fingerprint=alert.fingerprint, closed_at__isnull=True)
            .first()
        )
        if alert.firing and incident is None:
            _open(company, alert, now)
            opened += 1
        elif alert.firing and incident is not None and incident.calmed_at is not None:
            incident.calmed_at = None
            incident.save(update_fields=["calmed_at"])
            _note(incident, RUNNER, "Сповіщення повернулося.", now)
        elif not alert.firing and incident is not None and incident.calmed_at is None:
            incident.calmed_at = now
            incident.save(update_fields=["calmed_at"])
            _note(incident, RUNNER, "Сповіщення зникло.", now)
    return opened


@transaction.atomic
def notice_silence(company: Company, now: datetime) -> None:
    """Dead monitoring reports nothing, which looks the same as a quiet day."""
    beat, _ = Beat.objects.get_or_create(name=MONITORING, defaults={"heard_at": now})
    longest = timedelta(minutes=company.policy.monitoring_silent_after_minutes)
    since = day_and_time(beat.heard_at, company)
    silence = Alert(
        fingerprint="monitoring is silent",
        name="MonitoringSilent",
        firing=now - beat.heard_at > longest,
        severity=Severity.CRITICAL,
        service=MONITORING,
        summary=f"Моніторинг мовчить з {since}: про жодну поломку зараз не дізнаємося.",
        first_step="На сервері: docker compose ps prometheus alertmanager.",
        runbook="",
    )
    # One incident for one silence, also when it is closed before the monitoring is back.
    known = Incident.objects.filter(
        fingerprint=silence.fingerprint, opened_at__gt=beat.heard_at, closed_at__isnull=False
    )
    if not (silence.firing and known.exists()):
        receive(company, [silence], now)


def _open(company: Company, alert: Alert, now: datetime) -> None:
    answer = triage(alert.severity, now, company.about.week, company.policy.alert_promises)
    service = next((one for one in company.services if one.id == alert.service), None)
    incident = Incident.objects.create(
        fingerprint=alert.fingerprint,
        alert=alert.name,
        service=service.id if service else "",
        severity=alert.severity.value,
        summary=alert.summary or alert.name,
        first_step=alert.first_step,
        runbook=alert.runbook or (service.runbook if service else ""),
        opened_at=now,
        respond_by=answer.respond_by,
    )
    record(RUNNER, "incident.opened", f"incident {incident.pk}", now, alert=alert.name)
    text = (
        f"Інцидент №{incident.pk} ({Incident.Level(incident.severity).label}): {incident.summary} "
        f"Перший крок: {alert.first_step or 'див. інструкцію'} "
        f"Відповісти до {day_and_time(answer.respond_by, company)}."
    )
    tell(DESK_CHANNEL, text, now)
    if answer.wake_on_call:
        _escalate(RUNNER, incident, company.about.on_call, "критичний інцидент поза зміною", now)


def _locked(incident_id: int) -> Incident:
    incident = Incident.objects.select_for_update().filter(pk=incident_id).first()
    if incident is None:
        raise NotFound("Такого інциденту немає.")
    if incident.closed_at is not None:
        raise DeskError("Цей інцидент уже закрито.")
    return incident


def _note(incident: Incident, actor: Actor, text: str, now: datetime) -> None:
    IncidentNote.objects.create(incident=incident, at=now, author=actor.login, text=text)


@transaction.atomic
def take(actor: Actor, incident_id: int, now: datetime) -> Incident:
    need_operator(actor)
    person = need_person(actor)
    incident = _locked(incident_id)
    if incident.taken_by_id is not None and incident.taken_by_id != person.pk:
        raise DeskError("Цей інцидент уже хтось узяв.")
    if incident.taken_at is None:
        incident.taken_at = now
        incident.taken_by = person
        incident.save(update_fields=["taken_at", "taken_by"])
        record(actor, "incident.taken", f"incident {incident.pk}", now)
    return incident


@transaction.atomic
def add_note(actor: Actor, incident_id: int, text: str, now: datetime) -> Incident:
    """Operators write here, and the second line once the incident was passed to them."""
    incident = _locked(incident_id)
    if incident.escalated_to != actor.login:
        need_operator(actor)
    if not text.strip():
        raise DeskError("Нотатка порожня.")
    _note(incident, actor, text.strip(), now)
    return incident


@transaction.atomic
def escalate(actor: Actor, company: Company, incident_id: int, why: str, now: datetime) -> Incident:
    """Pass it to the second line: the owner of the service, or the engineer on call."""
    need_operator(actor)
    incident = _locked(incident_id)
    if incident.escalated_at is not None:
        raise DeskError(f"Уже передано: {incident.escalated_to}.")
    if not why.strip():
        raise DeskError("Напишіть, що вже перевірено і чому передаєте.")
    services = {service.id: service for service in company.services}
    to = services[incident.service].owner if incident.service else company.about.on_call
    _escalate(actor, incident, to, why.strip(), now)
    return incident


def _escalate(actor: Actor, incident: Incident, to: str, why: str, now: datetime) -> None:
    incident.escalated_at = now
    incident.escalated_to = to
    incident.save(update_fields=["escalated_at", "escalated_to"])
    whom = Person.objects.filter(login=to).values_list("full_name", flat=True).first() or to
    _note(incident, actor, f"Передано другій лінії, це {whom}: {why}", now)
    record(actor, "incident.escalated", f"incident {incident.pk}", now, to=to)
    tell(to, f"Вам передано інцидент №{incident.pk}: {incident.summary} ({why})", now)


@transaction.atomic
def escalate_unanswered(company: Company, now: datetime) -> int:
    """Nobody took it in the promised time, so it goes to the engineer on call by itself."""
    late = Incident.objects.select_for_update(skip_locked=True).filter(
        closed_at__isnull=True,
        taken_at__isnull=True,
        escalated_at__isnull=True,
        calmed_at__isnull=True,
        respond_by__lt=now,
    )
    count = 0
    for incident in late:
        _escalate(RUNNER, incident, company.about.on_call, "ніхто не відповів вчасно", now)
        count += 1
    return count


@transaction.atomic
def close_incident(actor: Actor, incident_id: int, what_it_was: str, now: datetime) -> Incident:
    need_operator(actor)
    incident = _locked(incident_id)
    if not what_it_was.strip():
        raise DeskError("Напишіть, що це було: наступна зміна шукатиме саме тут.")
    incident.closed_at = now
    incident.closed_by = actor.login
    incident.what_it_was = what_it_was.strip()
    incident.save(update_fields=["closed_at", "closed_by", "what_it_was"])
    record(actor, "incident.closed", f"incident {incident.pk}", now)
    return incident


# --- the end of a shift


@dataclass(frozen=True, slots=True)
class Shift:
    """What is open right now. The page "Сьогодні" and the evening summary show the same."""

    incidents: list[Incident]
    requests: list[AccessRequest]
    tasks: list[AccessStep]
    findings: list[Finding]
    deadlines: list[Deadline]
    troubled: list[ControlRun]

    @property
    def is_quiet(self) -> bool:
        return not (self.incidents or self.requests or self.tasks or self.findings
                    or self.deadlines or self.troubled)  # fmt: skip


def shift(company: Company, now: datetime) -> Shift:
    soon = now + company.policy.reminders.soon
    latest = ControlRun.objects.order_by("control", "-started_at", "-id").distinct("control")
    return Shift(
        incidents=list(Incident.objects.filter(closed_at__isnull=True).order_by("respond_by")),
        requests=list(
            AccessRequest.objects.select_related("person")
            .filter(status=AccessRequest.Status.WAITING)
            .order_by("answer_by")
        ),
        tasks=list(
            AccessStep.objects.select_related("person").filter(status=AccessStep.Status.OPEN)
        ),
        findings=list(Finding.objects.filter(status=Finding.Status.OPEN)),
        deadlines=list(Deadline.objects.filter(Q(ends_at__lte=soon) | ~Q(problem=""))),
        troubled=[run for run in latest if run.outcome == ControlRun.Outcome.FAILED],
    )


def hand_over(actor: Actor, company: Company, now: datetime) -> Shift:
    """Write to the desk's channel what the next shift takes over."""
    need_operator(actor)
    state = shift(company, now)
    tell_all({DESK_CHANNEL}, handover_text(company, state, now), now)
    return state


def handover_text(company: Company, state: Shift, now: datetime) -> str:
    title = f"**Підсумок зміни, {day_and_time(now, company)}**"
    if state.is_quiet:
        return f"{title}\nНічого відкритого."
    late = sum(request.answer_by < now for request in state.requests)
    lines = [
        title,
        *(_incident_line(one) for one in state.incidents),
    ]
    if state.requests:
        lines.append(f"- Заявки чекають: {len(state.requests)}, прострочено: {late}")
    if state.tasks:
        lines.append(f"- Зробити вручну: {len(state.tasks)}")
    if state.findings:
        lines.append(f"- Знахідки без рішення: {len(state.findings)}")
    lines += [f"- Строк: {one.subject} — {_deadline_line(company, one)}" for one in state.deadlines]
    lines += [f"- Не вдалася перевірка «{run.control}»: {run.summary}" for run in state.troubled]
    return "\n".join(lines)


def _incident_line(incident: Incident) -> str:
    who = incident.taken_by.full_name if incident.taken_by else "ніхто не взяв"
    calm = "; сповіщення вже зникло, лишилося закрити" if incident.calmed_at else ""
    return f"- Інцидент №{incident.pk}: {incident.summary} ({who}{calm})"


def _deadline_line(company: Company, deadline: Deadline) -> str:
    if deadline.problem:
        return deadline.problem
    assert deadline.ends_at is not None  # noqa: S101 - a constraint: no date means a problem
    return deadline.ends_at.astimezone(company.about.timezone).strftime("%d.%m.%Y")
