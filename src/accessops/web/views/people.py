"""The people and everything each of them can open."""

from django.db.models import Count, F, Q
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accessops.registers.models import AccessStep, Grant, KnownAccount, OrderKind, Person
from accessops.usecases import orders
from accessops.usecases.base import NotFound, service_of
from accessops.usecases.grants import open_grants
from accessops.usecases.people import close_at_once
from accessops.usecases.who import may_see_person
from accessops.web import register
from accessops.web.door import DeskRequest, for_operators, for_people, for_readers
from accessops.web.shown import act, page_of, text

STATES = {
    "working": "працюють",
    "leaving": "звільняються",
    "coming": "ще не вийшли",
    "left": "пішли",
}


@for_readers
@require_GET
def people(request: DeskRequest) -> HttpResponse:
    state = request.GET.get("state", "working")
    words = request.GET.get("q", "").strip()[:100]
    now = request.now
    today = now.astimezone(register.company().about.timezone).date()
    has_left = Q(closes_at__lte=now)
    conditions = {
        "working": ~has_left | Q(closes_at=None),
        "leaving": Q(closes_at__gt=now),
        "coming": Q(start_date__gt=today) & (Q(closes_at=None) | ~has_left),
        "left": has_left,
    }
    if state not in conditions:
        raise NotFound("Такого відбору немає.")
    found = Person.objects.filter(conditions[state])
    if words:
        found = found.filter(
            Q(full_name__icontains=words) | Q(login__icontains=words) | Q(email__icontains=words)
        )
    page = page_of(found.select_related("manager"), ["full_name"], request.GET.get("after", ""))
    held = Grant.objects.filter(open_grants(now), person__in=page.rows, opened_at__lte=now)
    services = dict(
        held.order_by().values_list("person").annotate(count=Count("service", distinct=True))
    )
    shown = {
        "page": page,
        "people": [(one, services.get(one.pk, 0)) for one in page.rows],
        "total": found.count(),
        "state": state,
        "states": STATES,
        "words": words,
    }
    return render(request, "desk/people.html", shown)


def _seen_person(request: DeskRequest, login: str) -> Person:
    person = Person.objects.select_related("manager").filter(login=login).first()
    if person is None or not may_see_person(request.actor, person):
        raise NotFound("Такої людини немає, або її картка не для вас.")
    return person


@for_people
@require_GET
def person(request: DeskRequest, login: str) -> HttpResponse:
    one = _seen_person(request, login)
    company = register.company()
    accounts = KnownAccount.objects.filter(person=one).order_by("-active", "service")
    by_hand = {service.id for service in company.services if service.by_hand}
    shown = {
        "person": one,
        "has_left": one.has_left(request.now),
        "grants": Grant.objects.filter(open_grants(request.now), person=one).order_by(
            "service", "role"
        ),
        "coming": Grant.objects.filter(person=one, opened_at__gt=request.now, closed_at=None),
        "closed": Grant.objects.filter(person=one)
        .exclude(open_grants(request.now))
        .filter(opened_at__lte=request.now)
        .order_by(F("closed_at").desc(nulls_first=True), "-id")[:50],
        "accounts": [(account, account.service not in by_hand) for account in accounts],
        "steps": AccessStep.objects.filter(person=one).order_by("-opened_at", "-id")[:50],
        "team": one.team.filter(Q(closes_at=None) | Q(closes_at__gt=request.now)),
    }
    return render(request, "desk/person.html", shown)


@for_operators
@require_POST
def close_now(request: DeskRequest, login: str) -> HttpResponse:
    reason = text(request, "note")
    return act(
        request,
        lambda: close_at_once(request.actor, register.company(), login, reason, request.now),
        "Увесь доступ закривається. За хвилину перевірте тут, що записи закрито.",
        reverse("person", args=[login]),
    )


@for_operators
@require_POST
def new_password(request: DeskRequest, login: str, service_id: str) -> HttpResponse:
    service_of(register.company(), service_id)
    _seen_person(request, login)
    return act(
        request,
        lambda: orders.place(
            request.actor, OrderKind.RESET_PASSWORD, request.now, service_id, login
        ),
        "Доручено. Людина отримає повідомлення, коли пароль буде в конверті.",
        reverse("person", args=[login]),
    )
