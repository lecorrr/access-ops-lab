"""What waits for this person now, and what they have."""

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from accessops.registers.models import AccessRequest, Envelope, Grant, Review, ServiceRequest
from accessops.usecases import controls, envelopes, grants, incidents
from accessops.usecases.requests import may_decide_on_services, visible_requests, voice_in
from accessops.web import register
from accessops.web.door import DeskRequest, for_operators, for_people
from accessops.web.shown import act, page_of, text


def _to_decide(request: DeskRequest) -> list[AccessRequest]:
    company = register.company()
    waiting = visible_requests(request.actor, company).filter(status=AccessRequest.Status.WAITING)
    login = request.actor.login
    return [one for one in waiting.order_by("answer_by") if voice_in(company, one, login)]


@for_people
@require_GET
def today(request: DeskRequest) -> HttpResponse:
    company, now, actor = register.company(), request.now, request.actor
    shown: dict[str, object] = {
        "to_decide": _to_decide(request),
        "wishes": ServiceRequest.objects.filter(status=ServiceRequest.Status.WAITING)
        .exclude(asked_by=actor.person)
        .select_related("asked_by")
        if may_decide_on_services(actor, company)
        else [],
        "reviews": Review.objects.filter(signed_at__isnull=True, reviewer=actor.person)
        | Review.objects.filter(signed_at__isnull=True, deputy=actor.person),
        "envelopes": envelopes.waiting_for(actor, now),
    }
    if actor.may_read_registers:
        shown["shift"] = incidents.shift(company, now)
        shown["overdue"] = [one for one in controls.standings(company, now) if one.overdue]
    if actor.is_operator:
        shown["hand_over"] = envelopes.to_hand_over(actor, company, now).count()
    return render(request, "desk/today.html", shown)


@for_operators
@require_POST
def hand_over_shift(request: DeskRequest) -> HttpResponse:
    return act(
        request,
        lambda: incidents.hand_over(request.actor, register.company(), request.now),
        "Підсумок зміни надіслано в канал.",
        "today",
    )


@for_people
@require_GET
def mine(request: DeskRequest) -> HttpResponse:
    person = request.actor.person
    shown = {
        "grants": Grant.objects.filter(grants.open_grants(request.now), person=person).order_by(
            "service", "role"
        ),
        "envelopes": envelopes.waiting_for(request.actor, request.now),
        "requests": AccessRequest.objects.filter(person=person).order_by("-asked_at", "-id")[:20],
    }
    return render(request, "desk/mine.html", shown)


@for_people
@require_POST
def give_back(request: DeskRequest, grant_id: int) -> HttpResponse:
    reason = text(request, "note")
    return act(
        request,
        lambda: grants.give_back(request.actor, register.company(), grant_id, reason, request.now),
        "Доступ закривається.",
        "mine",
    )


# --- first passwords


@for_people
@require_POST
@never_cache
def open_envelope(request: DeskRequest, envelope_id: int) -> HttpResponse:
    password = envelopes.open_envelope(
        request.actor, register.company(), envelope_id, register.envelopes(), request.now
    )
    envelope = Envelope.objects.select_related("person").get(pk=envelope_id)
    return render(request, "desk/password.html", {"password": password, "envelope": envelope})


@for_operators
@require_GET
def to_hand_over(request: DeskRequest) -> HttpResponse:
    """Whoever starts first is on top. The person who stands here is found by name."""
    waiting = envelopes.to_hand_over(request.actor, register.company(), request.now)
    words = request.GET.get("q", "").strip()[:100]
    if words:
        waiting = waiting.filter(
            Q(person__full_name__icontains=words) | Q(person__login__icontains=words)
        )
    recent = (
        Envelope.objects.filter(service=register.company().about.sign_in)
        .exclude(opened_at=None)
        .select_related("person")
        .order_by("-opened_at")[:20]
    )
    shown = {
        "page": page_of(waiting, envelopes.FIRST_TO_START, request.GET.get("after", "")),
        "total": waiting.count(),
        "words": words,
        "recent": recent,
    }
    return render(request, "desk/envelopes.html", shown)


@for_operators
@require_POST
@never_cache
def hand_over_password(request: DeskRequest, envelope_id: int) -> HttpResponse:
    password = envelopes.hand_over(
        request.actor, register.company(), envelope_id, register.envelopes(), request.now
    )
    envelope = Envelope.objects.select_related("person").get(pk=envelope_id)
    return render(request, "desk/password.html", {"password": password, "envelope": envelope})
