"""What runs out, what it costs, and whether it could be restored."""

from django.db.models import Max
from django.db.models.functions import TruncDate
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from accessops.company import BY_HAND
from accessops.registers.models import (
    BackupState,
    Deadline,
    Grant,
    OrderKind,
    RestoreDrill,
    Rotation,
    SeatCount,
)
from accessops.usecases import credentials, orders, upkeep
from accessops.usecases.base import NotFound, service_of
from accessops.usecases.grants import open_grants
from accessops.web import register
from accessops.web.door import DeskRequest, for_operators, for_readers
from accessops.web.shown import act, text


@for_readers
@require_GET
def deadlines(request: DeskRequest) -> HttpResponse:
    rows = Deadline.objects.prefetch_related("reminders").order_by("ends_at", "subject")
    soon = request.now + register.company().policy.reminders.soon
    return render(request, "desk/deadlines.html", {"deadlines": rows, "soon": soon})


@for_readers
@require_GET
def costs(request: DeskRequest) -> HttpResponse:
    company = register.company()
    newest = SeatCount.objects.order_by("service", "-counted_at").distinct("service")
    counts = {one.service: one for one in newest}
    rows = []
    for service in company.services:
        if service.plan is not None and service.id in counts:
            seats = upkeep.seat_audit(company, service, request.now)
            rows.append((service, counts[service.id], seats.idle if seats else ()))
    monthly, saving = upkeep.total([count for _, count, _ in rows], company)
    shown = {
        "rows": rows,
        "monthly": monthly,
        "saving": saving,
        "unseen": [service.name for service, count, _ in rows if count.used is None],
        "counted_at": max((count.counted_at for _, count, _ in rows), default=None),
        "history": _by_day(),
    }
    return render(request, "desk/costs.html", shown)


def _by_day() -> list[dict[str, object]]:
    """The last twelve days with a count, each by its last one, added up over the services."""
    last = (
        SeatCount.objects.values(day=TruncDate("counted_at"))
        .annotate(at=Max("counted_at"))
        .order_by("-day")
    )
    moments = [row["at"] for row in last[:12]]
    totals: dict[object, dict[str, object]] = {}
    for one in SeatCount.objects.filter(counted_at__in=moments):
        row = totals.setdefault(
            one.counted_at,
            {"at": one.counted_at, "monthly": 0, "saving": 0, "currency": one.currency},
        )
        row["monthly"] += one.monthly  # type: ignore[operator]
        row["saving"] += one.saving  # type: ignore[operator]
    return [totals[moment] for moment in moments]


@for_readers
@require_GET
def list_credentials(request: DeskRequest) -> HttpResponse:
    company = register.company()
    holders: dict[tuple[str, str], set[str]] = {}
    for grant in Grant.objects.filter(open_grants(request.now)).select_related("person"):
        holders.setdefault((grant.service, grant.role), set()).add(grant.person.login)
    rows = [
        {
            "credential": state.credential,
            "rotated_at": state.rotated_at,
            "due": credentials.explain(state.due) if state.due else "",
            "who": sorted(
                set().union(
                    *(
                        holders.get((access.service, access.role), set())
                        for access in state.credential.known_to
                    )
                )
            ),
            "by_hand": state.credential.rotates == BY_HAND,
        }
        for state in credentials.states(company, request.now)
    ]
    shown = {"rows": rows, "rotations": Rotation.objects.order_by("-started_at", "-id")[:30]}
    return render(request, "desk/credentials.html", shown)


@for_operators
@require_POST
def rotate(request: DeskRequest, credential_id: str) -> HttpResponse:
    credential = credentials.credential_of(register.company(), credential_id)
    if credential.rotates == BY_HAND:
        raise NotFound("Цей пароль змінюють руками.")
    return act(
        request,
        lambda: orders.place(
            request.actor, OrderKind.ROTATE, request.now, credential.service, credential.id
        ),
        "Доручено змінити. Служба перевірить, що старий більше не працює.",
        "credentials",
    )


@for_operators
@require_POST
def replaced(request: DeskRequest, credential_id: str) -> HttpResponse:
    note = text(request, "note")
    return act(
        request,
        lambda: credentials.replaced_by_hand(
            request.actor, register.company(), credential_id, note, request.now
        ),
        "Записано.",
        "credentials",
    )


@for_readers
@require_GET
def backups(request: DeskRequest) -> HttpResponse:
    company = register.company()
    states = {one.service: one for one in BackupState.objects.all()}
    proved = dict(
        RestoreDrill.objects.filter(outcome=RestoreDrill.Outcome.PASSED)
        .values_list("service")
        .annotate(last=Max("finished_at"))
    )
    copied = [
        (service, states.get(service.id), proved.get(service.id))
        for service in company.services
        if service.backup is not None
    ]
    shown = {
        "copied": copied,
        "not_copied": [one for one in company.services if one.backup is None],
        "drills": RestoreDrill.objects.order_by("-started_at", "-id")[:30],
    }
    return render(request, "desk/backups.html", shown)


@for_operators
@require_POST
def back_up(request: DeskRequest, service_id: str) -> HttpResponse:
    return _order_copy(request, service_id, OrderKind.BACK_UP, "Доручено зробити копію.")


@for_operators
@require_POST
def drill(request: DeskRequest, service_id: str) -> HttpResponse:
    said = "Доручено відновити останню копію на окремому сервері та звірити вміст."
    return _order_copy(request, service_id, OrderKind.DRILL, said)


def _order_copy(request: DeskRequest, service_id: str, kind: OrderKind, said: str) -> HttpResponse:
    if service_of(register.company(), service_id).backup is None:
        raise NotFound("Цей сервіс не копіюють.")
    return act(
        request,
        lambda: orders.place(request.actor, kind, request.now, service_id),
        said,
        "backups",
    )
