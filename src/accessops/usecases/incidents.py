"""The first line of monitoring: take an alert, act by the runbook, pass on, write down."""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Count, F, Q, QuerySet, Window
from django.db.models.functions import RowNumber

from accessops.company import Company, words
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
)
from accessops.usecases.controls import FINISHED, last_runs

# The alert that always fires. It proves that the whole way here works, so its silence is news.
WATCHDOG = "Watchdog"
MONITORING = "monitoring"
# More than this at once is one story, and nobody reads a hundred messages about it.
MANY = 10
INCIDENTS = "інцидент,інциденти,інцидентів"
AT_NIGHT = "критичний інцидент поза зміною"
NOBODY_CAME = "ніхто не відповів вчасно"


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
    reported = {alert.fingerprint: alert for alert in alerts}
    known = {
        incident.fingerprint: incident
        for incident in _in_order(
            Incident.objects.filter(fingerprint__in=reported, closed_at__isnull=True)
        )
    }
    opened = []
    for alert in reported.values():
        incident = known.get(alert.fingerprint)
        if alert.name == WATCHDOG:
            Beat.objects.update_or_create(name=MONITORING, defaults={"heard_at": now})
        elif incident is not None:
            _heard_again(incident, alert, now)
        elif alert.firing:
            opened.append(_open(company, alert, now))
    _tell_opened(company, opened, now)
    return len(opened)


def _heard_again(incident: Incident, alert: Alert, now: datetime) -> None:
    if alert.firing == (incident.calmed_at is None):
        return
    incident.calmed_at = None if alert.firing else now
    incident.save(update_fields=["calmed_at"])
    text = "Сповіщення повернулося." if alert.firing else "Сповіщення зникло."
    _note(incident, RUNNER, text, now)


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


def _open(company: Company, alert: Alert, now: datetime) -> Incident:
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
    if answer.wake_on_call:
        _escalate(RUNNER, incident, company.about.on_call, AT_NIGHT, now)
    return incident


def _tell_opened(company: Company, opened: Sequence[Incident], now: datetime) -> None:
    if len(opened) > MANY:
        first = min(opened, key=lambda one: (one.respond_by, one.pk))
        text = (
            f"Одразу {words.count(len(opened), INCIDENTS)}: {_by_alert(opened)}. Почніть із "
            f"№{first.pk}: {_what_to_do(company, first)}"
        )
        tell(DESK_CHANNEL, text, now, urgent=True)
    else:
        for one in opened:
            level = Incident.Level(one.severity).label
            text = f"Інцидент №{one.pk} ({level}): {_what_to_do(company, one)}"
            tell(DESK_CHANNEL, text, now, urgent=True)
    _tell_passed(company.about.on_call, [one for one in opened if one.escalated_at], AT_NIGHT, now)


def _what_to_do(company: Company, incident: Incident) -> str:
    return (
        f"{incident.summary} Перший крок: {incident.first_step or 'див. інструкцію'} "
        f"Відповісти до {day_and_time(incident.respond_by, company)}."
    )


def _by_alert(incidents: Iterable[Incident]) -> str:
    """`DiskAlmostFull 480, CodeDown 20`: the most frequent ones."""
    names = Counter(incident.alert for incident in incidents)
    return ", ".join(f"{name} {number}" for name, number in names.most_common(5))


def _same_trouble(incident: Incident) -> Q:
    return Q(alert=incident.alert, service=incident.service, closed_at__isnull=True)


def alike(incident: Incident) -> int:
    """How many others are open that the same alert made about the same service."""
    return Incident.objects.filter(_same_trouble(incident)).exclude(pk=incident.pk).count()


def _locked(incident_id: int, with_alike: bool = False) -> list[Incident]:
    """An open incident, and after it the others like it if they are wanted.

    Everybody who locks several takes them in the order of their numbers, in one go. Two people
    who close the same flood wait for each other, and neither is thrown out.
    """
    this = Incident.objects.filter(pk=incident_id).first()
    if this is None:
        raise NotFound("Такого інциденту немає.")
    wanted = Q(pk=this.pk)
    if with_alike:
        wanted |= _same_trouble(this)
    found = {one.pk: one for one in _in_order(Incident.objects.filter(wanted))}
    this = found.pop(this.pk)
    if this.closed_at is not None:
        raise DeskError("Цей інцидент уже закрито.")
    return [this, *found.values()]


def _in_order(incidents: QuerySet[Incident]) -> QuerySet[Incident]:
    return incidents.select_for_update().order_by("pk")


def _note(incident: Incident, actor: Actor, text: str, now: datetime) -> None:
    IncidentNote.objects.create(incident=incident, at=now, author=actor.login, text=text)


@transaction.atomic
def take(actor: Actor, incident_id: int, now: datetime, with_alike: bool = False) -> Incident:
    need_operator(actor)
    person = need_person(actor)
    incident, *others = _locked(incident_id, with_alike)
    if incident.taken_by_id is not None and incident.taken_by_id != person.pk:
        raise DeskError("Цей інцидент уже хтось узяв.")
    for one in (incident, *others):
        if one.taken_at is None:
            one.taken_at = now
            one.taken_by = person
            one.save(update_fields=["taken_at", "taken_by"])
            record(actor, "incident.taken", f"incident {one.pk}", now)
    return incident


@transaction.atomic
def add_note(actor: Actor, incident_id: int, text: str, now: datetime) -> Incident:
    """Operators write here, and the second line once the incident was passed to them."""
    (incident,) = _locked(incident_id)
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
    (incident,) = _locked(incident_id)
    if incident.escalated_at is not None:
        raise DeskError(f"Уже передано: {incident.escalated_to}.")
    if not why.strip():
        raise DeskError("Напишіть, що вже перевірено і чому передаєте.")
    services = {service.id: service for service in company.services}
    to = services[incident.service].owner if incident.service else company.about.on_call
    _escalate(actor, incident, to, why.strip(), now)
    _tell_passed(to, [incident], why.strip(), now)
    return incident


def _escalate(actor: Actor, incident: Incident, to: str, why: str, now: datetime) -> None:
    incident.escalated_at = now
    incident.escalated_to = to
    incident.save(update_fields=["escalated_at", "escalated_to"])
    whom = Person.objects.filter(login=to).values_list("full_name", flat=True).first() or to
    _note(incident, actor, f"Передано другій лінії, це {whom}: {why}", now)
    record(actor, "incident.escalated", f"incident {incident.pk}", now, to=to)


def _tell_passed(to: str, passed: Sequence[Incident], why: str, now: datetime) -> None:
    if len(passed) > MANY:
        many = words.count(len(passed), INCIDENTS)
        tell(to, f"Вам передано {many}: {_by_alert(passed)} ({why})", now, urgent=True)
        return
    for one in passed:
        text = f"Вам передано інцидент №{one.pk}: {one.summary} ({why})"
        tell(to, text, now, urgent=True)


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
    passed = list(late)
    for incident in passed:
        _escalate(RUNNER, incident, company.about.on_call, NOBODY_CAME, now)
    _tell_passed(company.about.on_call, passed, NOBODY_CAME, now)
    return len(passed)


@transaction.atomic
def close_incident(
    actor: Actor, incident_id: int, what_it_was: str, now: datetime, with_alike: bool = False
) -> Incident:
    need_operator(actor)
    incident, *others = _locked(incident_id, with_alike)
    if not what_it_was.strip():
        raise DeskError("Напишіть, що це було: наступна зміна шукатиме саме тут.")
    for one in (incident, *others):
        one.closed_at = now
        one.closed_by = actor.login
        one.what_it_was = what_it_was.strip()
        one.save(update_fields=["closed_at", "closed_by", "what_it_was"])
        record(actor, "incident.closed", f"incident {one.pk}", now)
    return incident


# --- the end of a shift


@dataclass(frozen=True, slots=True)
class Trouble:
    """A line in the list of open incidents. It stands for one of them, or for a whole flood."""

    incident: Incident
    count: int = 1

    @property
    def others(self) -> int:
        return self.count - 1


def troubles(service: str | None = None) -> list[Trouble]:
    """What is open now, the most pressing first; more than `MANY` alike are one line."""
    same = [F("alert"), F("service"), F("taken_by"), F("is_calm")]
    rows = (
        Incident.objects.filter(closed_at__isnull=True)
        .annotate(is_calm=Q(calmed_at__isnull=False))
        .annotate(
            count=Window(Count("pk"), partition_by=same),
            place=Window(RowNumber(), partition_by=same, order_by=["respond_by", "pk"]),
        )
        .filter(Q(count__lte=MANY) | Q(place=1))
        .select_related("taken_by")
        .order_by("respond_by", "pk")
    )
    if service is not None:
        rows = rows.filter(service=service)
    return [Trouble(one, one.count if one.count > MANY else 1) for one in rows]


@dataclass(frozen=True, slots=True)
class Shift:
    """What is open right now. The page "Сьогодні" and the evening summary show the same."""

    troubles: list[Trouble]
    requests: int
    late_requests: int
    tasks: int
    findings: int
    deadlines: list[Deadline]
    failed: list[ControlRun]

    @property
    def incidents(self) -> int:
        return sum(one.count for one in self.troubles)

    @property
    def is_quiet(self) -> bool:
        return not (self.troubles or self.requests or self.tasks or self.findings
                    or self.deadlines or self.failed)  # fmt: skip


def shift(company: Company, now: datetime) -> Shift:
    soon = now + company.policy.reminders.soon
    requests = AccessRequest.objects.filter(status=AccessRequest.Status.WAITING)
    return Shift(
        troubles=troubles(),
        requests=requests.count(),
        late_requests=requests.filter(answer_by__lt=now).count(),
        tasks=AccessStep.objects.filter(status=AccessStep.Status.OPEN).count(),
        findings=Finding.objects.filter(status=Finding.Status.OPEN).count(),
        deadlines=list(Deadline.objects.filter(Q(ends_at__lte=soon) | ~Q(problem=""))),
        failed=[
            run
            for run in last_runs(company, FINISHED).values()
            if run.outcome == ControlRun.Outcome.FAILED
        ],
    )


def hand_over(actor: Actor, company: Company, now: datetime) -> Shift:
    """Write to the desk's channel what the next shift takes over."""
    need_operator(actor)
    state = shift(company, now)
    tell(DESK_CHANNEL, handover_text(company, state, now), now)
    return state


def handover_text(company: Company, state: Shift, now: datetime) -> str:
    title = f"**Підсумок зміни, {day_and_time(now, company)}**"
    if state.is_quiet:
        return f"{title}\nНічого відкритого."
    lines = [
        title,
        *(_trouble_line(one) for one in state.troubles),
    ]
    if state.requests:
        lines.append(f"- Заявки чекають: {state.requests}, прострочено: {state.late_requests}")
    if state.tasks:
        lines.append(f"- Зробити вручну: {state.tasks}")
    if state.findings:
        lines.append(f"- Знахідки без рішення: {state.findings}")
    lines += [f"- Строк: {one.subject} — {_deadline_line(company, one)}" for one in state.deadlines]
    lines += [f"- Не вдалася перевірка «{run.control}»: {run.summary}" for run in state.failed]
    return "\n".join(lines)


def _trouble_line(trouble: Trouble) -> str:
    incident = trouble.incident
    who = incident.taken_by.full_name if incident.taken_by else "ніхто не взяв"
    calm = "; сповіщення вже зникло, лишилося закрити" if incident.calmed_at else ""
    more = f", і ще {trouble.others} таких самих" if trouble.others else ""
    return f"- Інцидент №{incident.pk}: {incident.summary} ({who}{calm}){more}"


def _deadline_line(company: Company, deadline: Deadline) -> str:
    if deadline.problem:
        return deadline.problem
    assert deadline.ends_at is not None  # noqa: S101 - a constraint: no date means a problem
    return deadline.ends_at.astimezone(company.about.timezone).strftime("%d.%m.%Y")
