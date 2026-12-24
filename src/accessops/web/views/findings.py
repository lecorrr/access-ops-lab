"""What does not match the register, and what has to be done by hand."""

from datetime import timedelta

from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accessops.connectors.tables import USER_COLUMNS, parse_users
from accessops.ports import OutsideError
from accessops.registers.models import AccessStep, Finding, KnownAccount, OrderKind
from accessops.usecases import by_hand, findings, orders
from accessops.usecases.base import DeskError, service_of
from accessops.web import register
from accessops.web.door import DeskRequest, for_operators, for_readers
from accessops.web.forms import UserListForm
from accessops.web.shown import PAGE, act, back, page_of, text
from accessops.web.templatetags.desk import day

Kind = Finding.Kind
# These say that an account should not be there, so they can be settled by closing it.
CAN_CLOSE = {Kind.UNKNOWN_ACCOUNT, Kind.NOT_APPROVED, Kind.ROLE_RAISED, Kind.SECOND_ACCOUNT}
WHAT_TO_DO = {
    Kind.UNKNOWN_ACCOUNT: "Запитайте власника сервісу, чий це запис. Нічий — закрийте.",
    Kind.NOT_APPROVED: "Закрийте, або нехай людина подасть заявку.",
    Kind.ROLE_RAISED: "З'ясуйте, хто підняв права. Закриття поверне погоджену роль.",
    Kind.SECOND_ACCOUNT: "Один запис на людину: закрийте зайвий.",
    Kind.CLOSURES_HELD: "Перевірте кадрову таблицю. Якщо все правильно, підтвердьте закриття.",
    Kind.SERVICE_FULL: "Звільніть місце: закрийте зайві записи або розширте план сервісу.",
    Kind.OWNER_LEFT: "Призначте нового відповідального у файлі сервісу в папці company.",
    Kind.POSITION_UNKNOWN: "Додайте посаду до company/standards.yaml.",
    Kind.SEATS_OVER: "Докупіть місця або закрийте тих, хто не заходить (сторінка «Витрати»).",
    Kind.LIST_OLD: "Вивантажте список користувачів із сервісу й завантажте його тут.",
    Kind.RUNBOOK_OLD: "Перечитайте інструкцію, виправте її й оновіть дату.",
    Kind.CREDENTIAL_DUE: "Змініть пароль за інструкцією (сторінка «Паролі сервісів»).",
    Kind.REVIEW_LATE: "Нагадайте власникові сервісу закінчити перегляд.",
}


@for_readers
@require_GET
def list_findings(request: DeskRequest) -> HttpResponse:
    rows = Finding.objects.select_related("person")
    waiting = rows.filter(status=Finding.Status.OPEN)
    page = page_of(waiting, ["kind", "opened_at"], request.GET.get("after", ""))
    until = request.now + timedelta(days=register.company().policy.accept_findings_for_days)
    shown = {
        "accept_words": f"Прийняти до {day(until)}",
        "page": page,
        "total": waiting.count(),
        "open": [
            (finding, WHAT_TO_DO[Kind(finding.kind)], finding.kind in CAN_CLOSE)
            for finding in page.rows
        ],
        "accepted": rows.filter(status=Finding.Status.ACCEPTED).order_by("accepted_until"),
        "closed": rows.filter(status=Finding.Status.CLOSED).order_by("-closed_at", "-id")[:30],
    }
    return render(request, "desk/findings.html", shown)


@for_operators
@require_POST
def accept(request: DeskRequest, finding_id: int) -> HttpResponse:
    comment = text(request, "note")
    return act(
        request,
        lambda: findings.accept(
            request.actor, register.company(), finding_id, comment, request.now
        ),
        "Прийнято до дати: тоді служба нагадає знову.",
        "findings",
    )


@for_operators
@require_POST
def close_access(request: DeskRequest, finding_id: int) -> HttpResponse:
    found = findings.open_one(finding_id)
    return act(
        request,
        lambda: orders.place(
            request.actor, OrderKind.CLOSE_FOUND, request.now, found.service, str(found.pk)
        ),
        "Доручено закрити. Результат на сторінці «Доручення».",
        "findings",
    )


@for_operators
@require_POST
def confirm_closures(request: DeskRequest, service_id: str) -> HttpResponse:
    service_of(register.company(), service_id)
    return act(
        request,
        lambda: orders.place(request.actor, OrderKind.CONFIRM_CLOSURES, request.now, service_id),
        "Доручено закрити всі затримані записи.",
        "findings",
    )


@for_operators
@require_POST
def confirm_people(request: DeskRequest) -> HttpResponse:
    return act(
        request,
        lambda: orders.place(request.actor, OrderKind.CONFIRM_LEAVERS, request.now),
        "Доручено прийняти кадрову таблицю як є.",
        "today",
    )


# --- services without an API


@for_readers
@require_GET
def tasks(request: DeskRequest) -> HttpResponse:
    """Every service with its most urgent tasks, or all the tasks of the one that is chosen."""
    company = register.company()
    chosen = request.GET.get("service", "")
    after = request.GET.get("after", "") if chosen else ""
    waiting = AccessStep.objects.filter(status=AccessStep.Status.OPEN).select_related("person")
    counts = dict(waiting.order_by().values_list("service").annotate(count=Count("pk")))
    checked = dict(
        KnownAccount.objects.order_by("service", "-checked_at")
        .distinct("service")
        .values_list("service", "checked_at")
    )
    services = [
        (
            service,
            counts.get(service.id, 0),
            page_of(waiting.filter(service=service.id), ["due_at"], after, PAGE if chosen else 10),
            checked.get(service.id),
        )
        for service in ([service_of(company, chosen)] if chosen else company.services)
        if service.by_hand and service.roles
    ]
    shown = {
        "columns": USER_COLUMNS,
        "chosen": chosen,
        "services": services,
        "done": AccessStep.objects.filter(by_hand=True, status=AccessStep.Status.DONE)
        .select_related("person")
        .order_by("-finished_at", "-id")[:30],
    }
    return render(request, "desk/tasks.html", shown)


@for_operators
@require_POST
def finish_task(request: DeskRequest, task_id: int) -> HttpResponse:
    note = text(request, "note")
    return act(
        request,
        lambda: by_hand.finish_task(request.actor, register.company(), task_id, note, request.now),
        "Записано.",
        back(request, reverse("tasks")),
    )


@for_operators
@require_POST
def upload_users(request: DeskRequest, service_id: str) -> HttpResponse:
    company = register.company()
    service = service_of(company, service_id)

    def take() -> None:
        form = UserListForm(request.POST, request.FILES)
        if not form.is_valid():
            raise DeskError(" ".join(str(error) for error in form.errors["users"]))
        try:
            accounts = parse_users(service.name, form.cleaned_data["users"])
        except OutsideError as error:
            raise DeskError(f"Файл не прочитано: {error}") from error
        by_hand.import_list(request.actor, company, service_id, accounts, request.now)

    return act(request, take, f"Список «{service.name}» звірено з реєстром.", "tasks")
