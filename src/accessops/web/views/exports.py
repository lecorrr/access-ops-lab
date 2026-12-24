"""The registers as tables, for an auditor or an accountant."""

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime

from django.http import HttpResponse
from django.utils.timezone import localtime
from django.views.decorators.http import require_GET

from accessops.company import Company
from accessops.registers.models import Deadline, Grant, KnownAccount, SeatCount
from accessops.usecases.base import NotFound, record
from accessops.usecases.credentials import explain, states
from accessops.usecases.grants import open_grants
from accessops.web import register
from accessops.web.door import DeskRequest, for_readers
from accessops.web.tables import csv_file
from accessops.web.templatetags.desk import day, role, service

Table = tuple[Sequence[str], Iterable[Sequence[object]]]


def _at(moment: datetime | None) -> str:
    """Without the unbreakable space of the pages, which a spreadsheet takes for text."""
    return f"{localtime(moment):%d.%m.%Y %H:%M}" if moment else ""


def _access(company: Company, now: datetime) -> Table:
    seen = {
        (account.person_id, account.service): account.last_seen
        for account in KnownAccount.objects.filter(active=True).exclude(person=None)
    }
    grants = (
        Grant.objects.filter(open_grants(now))
        .select_related("person")
        .order_by("person__full_name", "service", "role")
    )
    columns = ("Людина", "Логін", "Відділ", "Посада", "Сервіс", "Роль", "Підстава",
               "Відкрито", "Діє до", "Останній вхід")  # fmt: skip
    return columns, (
        (
            grant.person.full_name, grant.person.login, grant.person.department,
            grant.person.position, service(grant.service), role(grant.service, grant.role),
            grant.because, day(grant.opened_at), day(grant.expires_at),
            _at(seen.get((grant.person_id, grant.service))),
        )
        for grant in grants
    )  # fmt: skip


def _deadlines(company: Company, now: datetime) -> Table:
    columns = ("Що", "Вид", "Сервіс", "Закінчується", "Продовжується само", "Відповідає",
               "Заступник", "Проблема")  # fmt: skip
    return columns, (
        (
            one.subject, one.get_kind_display(), service(one.service), day(one.ends_at),
            "так" if one.renews_itself else "ні", one.owner, one.deputy, one.problem,
        )
        for one in Deadline.objects.order_by("ends_at", "subject")
    )  # fmt: skip


def _costs(company: Company, now: datetime) -> Table:
    newest = SeatCount.objects.order_by("service", "-counted_at").distinct("service")
    columns = ("Сервіс", "Пораховано", "Куплено місць", "Користуються", "Давно не заходили",
               "На місяць", "Можна заощадити", "Валюта")  # fmt: skip
    return columns, (
        (
            service(one.service), day(one.counted_at), one.bought,
            *(("список не звіряли", "", one.monthly, "") if one.used is None
              else (one.used, one.idle, one.monthly, one.saving)),
            one.currency,
        )
        for one in newest
    )  # fmt: skip


def _credentials(company: Company, now: datetime) -> Table:
    columns = ("Пароль або ключ", "Сервіс", "Де лежить", "Хто користується", "Міняти кожні, днів",
               "Змінено", "Час міняти", "Відповідає")  # fmt: skip
    return columns, (
        (
            state.credential.name, service(state.credential.service), state.credential.kept_in,
            state.credential.used_by, state.credential.rotate_every_days, day(state.rotated_at),
            explain(state.due) if state.due else "", state.credential.owner,
        )
        for state in states(company, now)
    )  # fmt: skip


TABLES: dict[str, Callable[[Company, datetime], Table]] = {
    "access": _access,
    "deadlines": _deadlines,
    "costs": _costs,
    "credentials": _credentials,
}


@for_readers
@require_GET
def export(request: DeskRequest, name: str) -> HttpResponse:
    if name not in TABLES:
        raise NotFound("Такої таблиці немає.")
    columns, rows = TABLES[name](register.company(), request.now)
    # Who took a copy of the whole register is a question that an audit asks.
    record(request.actor, "exported", name, request.now)
    return csv_file(f"{name}-{request.now:%Y-%m-%d}", columns, rows)
