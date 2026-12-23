"""Whether the registers themselves are in order: owners, standards, user lists, runbooks."""

from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timedelta

from django.db.models import Max

from accessops.company import Company, Runbook
from accessops.registers.models import (
    AccessRequest,
    AccessStep,
    ControlRun,
    Finding,
    Grant,
    Incident,
    KnownAccount,
    Person,
    Rotation,
    StandardException,
)
from accessops.usecases import findings
from accessops.usecases.base import Actor, need_operator, tell_all
from accessops.usecases.findings import Seen
from accessops.usecases.reviews import late_reviews

KINDS = (
    Finding.Kind.OWNER_LEFT,
    Finding.Kind.POSITION_UNKNOWN,
    Finding.Kind.LIST_OLD,
    Finding.Kind.RUNBOOK_OLD,
    Finding.Kind.REVIEW_LATE,
)


def check_registers(
    actor: Actor, company: Company, runbooks: Mapping[str, Runbook], now: datetime
) -> int:
    """Open a finding for everything that has quietly gone out of date; return how many wait."""
    need_operator(actor)
    seen = [
        *_owners_who_left(company, now),
        *_unknown_positions(company, now),
        *_old_lists(company, now),
        *_old_runbooks(company, runbooks, now),
        *_late_reviews(company, now),
    ]
    return findings.sync(KINDS, None, seen, now)


def responsible(company: Company) -> Iterator[tuple[str, str, str]]:
    """Everyone the register relies on: login, service id or an empty string, for what."""
    about = company.about
    for login, what in (
        (about.security, "безпека"),
        (about.security_deputy, "заступник безпеки"),
        (about.on_call, "черговий інженер"),
    ):
        yield login, "", what
    for service in company.services:
        yield service.owner, service.id, f"власник «{service.name}»"
        yield service.deputy, service.id, f"заступник «{service.name}»"
    for credential in company.credentials:
        yield credential.owner, credential.service, f"власник «{credential.name}»"
        yield credential.deputy, credential.service, f"заступник «{credential.name}»"
    for domain in company.watched.domains:
        yield domain.owner, "", f"власник домену {domain.name}"
        yield domain.deputy, "", f"заступник для домену {domain.name}"
    for certificate in company.watched.certificates:
        yield certificate.owner, "", f"власник сертифіката {certificate.host}"
        yield certificate.deputy, "", f"заступник для сертифіката {certificate.host}"


def _owners_who_left(company: Company, now: datetime) -> Iterator[Seen]:
    working = {person.login for person in Person.objects.all() if not person.has_left(now)}
    duties: dict[str, list[str]] = {}
    for login, _, what in responsible(company):
        if login not in working:
            duties.setdefault(login, []).append(what)
    for login, theirs in duties.items():
        text = f"{login} не працює, але в реєстрі це: {', '.join(theirs)}. Призначте іншу людину."
        yield Seen(Finding.Kind.OWNER_LEFT, "", login, text, login)


def _unknown_positions(company: Company, now: datetime) -> Iterator[Seen]:
    for person in Person.objects.all():
        if person.has_left(now):
            continue
        missing = [
            f"{what} «{name}»"
            for what, name, known in (
                ("відділу", person.department, company.standards.departments),
                ("посади", person.position, company.standards.positions),
            )
            if name not in known
        ]
        if missing:
            text = f"{person.full_name}: у стандартах немає {' і '.join(missing)}."
            yield Seen(Finding.Kind.POSITION_UNKNOWN, "", person.login, text, person.login)


def _old_lists(company: Company, now: datetime) -> Iterator[Seen]:
    checked = dict(
        KnownAccount.objects.filter(confirmed=True)
        .values_list("service")
        .annotate(last=Max("checked_at"))
    )
    allowed = timedelta(days=company.policy.user_lists_checked_within_days)
    for service in company.services:
        if not service.by_hand or not service.roles:
            continue
        last = checked.get(service.id)
        if last is None or now - last > allowed:
            when = f"востаннє {last:%d.%m.%Y}" if last else "ще жодного разу"
            text = f"«{service.name}»: список користувачів звіряли {when}. Вивантажте новий."
            yield Seen(Finding.Kind.LIST_OLD, service.id, service.id, text)


def _old_runbooks(
    company: Company, runbooks: Mapping[str, Runbook], now: datetime
) -> Iterator[Seen]:
    today = now.astimezone(company.about.timezone).date()
    allowed = timedelta(days=company.policy.runbook_reread_after_days)
    for slug, runbook in sorted(runbooks.items()):
        if today - runbook.reread_on > allowed:
            text = f"Інструкцію «{runbook.title}» востаннє перечитано {runbook.reread_on:%d.%m.%Y}."
            yield Seen(Finding.Kind.RUNBOOK_OLD, "", slug, text)


def _late_reviews(company: Company, now: datetime) -> Iterator[Seen]:
    for review in late_reviews(now):
        service = company.service(review.service)
        text = f"Перегляд доступів до «{service.name}» за {review.period} прострочено."
        tell_all({review.reviewer.login, review.deputy.login}, text, now)
        yield Seen(Finding.Kind.REVIEW_LATE, service.id, review.period, text)


def dangling(company: Company) -> list[str]:
    """Open rows that point at something the register no longer has.

    A service leaves the register only after its access is closed. This stops a deploy that
    forgot to.
    """
    services = {service.id: set(service.ranked) for service in company.services}
    problems = set()
    with_role: Iterable[tuple[str, str, str]] = [
        *(("доступ", *row) for row in _open(Grant)),
        *(("виняток", *row) for row in _open(StandardException)),
        *(
            ("заявка", *row)
            for row in AccessRequest.objects.filter(
                status=AccessRequest.Status.WAITING
            ).values_list("service", "role")
        ),
    ]
    for what, service, role in with_role:
        if role not in services.get(service, set()):
            problems.add(f"{what} веде до {service}:{role}, якого немає в реєстрі")
    for step in AccessStep.objects.filter(status=AccessStep.Status.OPEN):
        if step.service not in services:
            problems.add(f"завдання веде до {step.service}, якого немає в реєстрі")
    for incident in Incident.objects.filter(closed_at__isnull=True).exclude(service=""):
        if incident.service not in services:
            problems.add(f"інцидент №{incident.pk} веде до {incident.service}, якого вже немає")
    credentials = {credential.id for credential in company.credentials}
    for name in _running(Rotation, "credential") - credentials:
        problems.add(f"зміна пароля {name} триває, а в реєстрі його немає")
    controls = {control.id for control in company.controls}
    for name in _running(ControlRun, "control") - controls:
        problems.add(f"перевірка {name} триває, а в реєстрі її немає")
    return sorted(problems)


def _open(model: type[Grant] | type[StandardException]) -> list[tuple[str, str]]:
    rows = model.objects.filter(closed_at__isnull=True)
    return list(rows.values_list("service", "role").distinct())


def _running(model: type[Rotation] | type[ControlRun], field: str) -> set[str]:
    return set(model.objects.filter(finished_at__isnull=True).values_list(field, flat=True))
