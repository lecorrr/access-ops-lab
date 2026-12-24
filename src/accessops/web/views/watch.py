"""Incidents, the regular duties, the orders and the journal."""

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from accessops.registers.models import ControlRun, Incident, JournalEntry, Order
from accessops.usecases import controls, incidents
from accessops.usecases.base import NotFound
from accessops.usecases.who import may_see_incident
from accessops.web import register
from accessops.web.door import DeskRequest, for_operators, for_people, for_readers
from accessops.web.shown import act, newest_first, text


@for_readers
@require_GET
def list_incidents(request: DeskRequest) -> HttpResponse:
    rows = Incident.objects.select_related("taken_by")
    shown = {
        "open": rows.filter(closed_at=None).order_by("respond_by"),
        "closed": newest_first(
            rows.exclude(closed_at=None), "opened_at", request.GET.get("before", ""), size=30
        ),
    }
    return render(request, "desk/incidents.html", shown)


@for_people
@require_GET
def incident(request: DeskRequest, incident_id: int) -> HttpResponse:
    one = Incident.objects.select_related("taken_by").filter(pk=incident_id).first()
    if one is None or not may_see_incident(request.actor, register.company(), one):
        raise NotFound("Такого інциденту немає, або він не для вас.")
    # The one that monitoring reported before is often the same trouble.
    earlier = Incident.objects.filter(alert=one.alert, service=one.service).exclude(pk=one.pk)
    shown = {
        "one": one,
        "notes": one.notes.order_by("at", "id"),
        "earlier": earlier.exclude(closed_at=None).order_by("-closed_at")[:5],
        "runbook": register.runbooks().get(one.runbook),
        "may_note": request.actor.is_operator or one.escalated_to == request.actor.login,
    }
    return render(request, "desk/incident.html", shown)


def _incident_page(incident_id: int) -> str:
    return reverse("incident", args=[incident_id])


@for_operators
@require_POST
def take(request: DeskRequest, incident_id: int) -> HttpResponse:
    return act(
        request,
        lambda: incidents.take(request.actor, incident_id, request.now),
        "Інцидент ваш. Почніть із першого кроку.",
        _incident_page(incident_id),
    )


@for_people
@require_POST
def note(request: DeskRequest, incident_id: int) -> HttpResponse:
    written = text(request, "note")
    return act(
        request,
        lambda: incidents.add_note(request.actor, incident_id, written, request.now),
        "Записано.",
        _incident_page(incident_id),
    )


@for_operators
@require_POST
def escalate(request: DeskRequest, incident_id: int) -> HttpResponse:
    why = text(request, "note")
    return act(
        request,
        lambda: incidents.escalate(
            request.actor, register.company(), incident_id, why, request.now
        ),
        "Передано другій лінії.",
        _incident_page(incident_id),
    )


@for_operators
@require_POST
def close(request: DeskRequest, incident_id: int) -> HttpResponse:
    what = text(request, "note")
    return act(
        request,
        lambda: incidents.close_incident(request.actor, incident_id, what, request.now),
        "Інцидент закрито.",
        _incident_page(incident_id),
    )


# --- the regular duties


@for_readers
@require_GET
def list_controls(request: DeskRequest) -> HttpResponse:
    waiting = set(
        ControlRun.objects.filter(
            outcome__in=[ControlRun.Outcome.ASKED, ControlRun.Outcome.RUNNING]
        ).values_list("control", flat=True)
    )
    standings = controls.standings(register.company(), request.now)
    shown = {"rows": [(one, one.control.id in waiting) for one in standings]}
    return render(request, "desk/controls.html", shown)


@for_readers
@require_GET
def control(request: DeskRequest, control_id: str) -> HttpResponse:
    found = next((one for one in register.company().controls if one.id == control_id), None)
    if found is None:
        raise NotFound("Такої перевірки немає в реєстрі.")
    runs = newest_first(
        ControlRun.objects.filter(control=control_id),
        "started_at",
        request.GET.get("before", ""),
        size=20,
    )
    return render(request, "desk/control.html", {"control": found, "runs": runs})


@for_operators
@require_POST
def ask_control(request: DeskRequest, control_id: str) -> HttpResponse:
    return act(
        request,
        lambda: controls.ask_to_run(request.actor, register.company(), control_id, request.now),
        "Виконавець візьметься за це протягом хвилини.",
        "controls",
    )


@for_readers
@require_GET
def list_orders(request: DeskRequest) -> HttpResponse:
    page = newest_first(Order.objects.all(), "asked_at", request.GET.get("before", ""))
    return render(request, "desk/orders.html", {"page": page})


# --- the journal


@for_readers
@require_GET
def journal(request: DeskRequest) -> HttpResponse:
    words = request.GET.get("q", "").strip()[:100]
    rows = JournalEntry.objects.all()
    if words:
        # Exact names, which the indexes serve. The journal is the one table that keeps growing.
        rows = rows.filter(Q(subject=words) | Q(actor=words) | Q(action=words))
    page = newest_first(rows, "at", request.GET.get("before", ""))
    return render(request, "desk/journal.html", {"page": page, "words": words})
