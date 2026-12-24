"""Requests: for access, and for services that the company does not have yet."""

from django.db.models import Q, QuerySet
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accessops.registers.models import AccessRequest, Grant, Person, ServiceRequest
from accessops.usecases import requests
from accessops.usecases.base import DeskError, NotAllowed, NotFound, service_of
from accessops.web import register
from accessops.web.door import DeskRequest, for_operators, for_people
from accessops.web.forms import AskForm, WishForm
from accessops.web.shown import act, newest_first, text


@for_people
@require_GET
def list_requests(request: DeskRequest) -> HttpResponse:
    company = register.company()
    visible = requests.visible_requests(request.actor, company)
    waiting = list(visible.filter(status=AccessRequest.Status.WAITING).order_by("answer_by"))
    login = request.actor.login
    decided = visible.exclude(status=AccessRequest.Status.WAITING)
    shown = {
        "waiting": [(one, requests.voice_in(company, one, login)) for one in waiting],
        "decided": newest_first(decided, "asked_at", request.GET.get("before", ""), size=30),
        "wishes": _visible_wishes(request).order_by("-asked_at", "-id")[:30],
    }
    return render(request, "desk/requests.html", shown)


def _people_to_ask_for(request: DeskRequest) -> list[Person]:
    """Oneself first, then the team; for an operator everybody who works here."""
    me = request.actor.person
    assert me is not None  # noqa: S101 - the door lets only people in
    works_here = Person.objects.filter(Q(closes_at=None) | Q(closes_at__gt=request.now))
    others = works_here if request.actor.is_operator else works_here.filter(manager=me)
    return [me, *others.exclude(pk=me.pk)]


@for_people
@require_http_methods(["GET", "POST"])
def ask(request: DeskRequest, service_id: str) -> HttpResponse:
    company = register.company()
    service = service_of(company, service_id)
    if not service.roles:
        raise NotFound("У цьому сервісі доступів не дають.")
    form = AskForm(service, _people_to_ask_for(request), request.POST or None)
    if form.is_valid():
        try:
            made = requests.ask_for_access(
                request.actor, company, form.cleaned_data["person"], form.ask(), request.now
            )
        except NotFound, NotAllowed:
            raise
        except DeskError as error:
            form.add_error(None, str(error))
        else:
            return redirect("request", made.pk)
    status = 422 if form.is_bound else 200
    return render(request, "desk/ask.html", {"service": service, "form": form}, status=status)


@for_people
@require_GET
def show_request(request: DeskRequest, request_id: int) -> HttpResponse:
    company = register.company()
    one = requests.visible_requests(request.actor, company).filter(pk=request_id).first()
    if one is None:
        raise NotFound("Такої заявки немає серед ваших.")
    waiting = one.status == AccessRequest.Status.WAITING
    shown = {
        "one": one,
        "approvals": one.approvals.select_related("decided_by").order_by("decided_at"),
        "voice": requests.voice_in(company, one, request.actor.login),
        "outstanding": requests.outstanding(company, one) if waiting else [],
        "may_withdraw": waiting
        and request.actor.person is not None
        and request.actor.person.pk in {one.person_id, one.asked_by_id},
        "grants": Grant.objects.filter(request=one),
        # Whoever decides should see what the person can open already.
        "held": Grant.objects.filter(person=one.person, service=one.service, closed_at=None),
    }
    return render(request, "desk/request.html", shown)


@for_people
@require_POST
def decide(request: DeskRequest, request_id: int) -> HttpResponse:
    agreed = request.POST.get("agreed") == "yes"
    comment = text(request, "note")
    return act(
        request,
        lambda: requests.decide(
            request.actor, register.company(), request_id, agreed, comment, request.now
        ),
        "Погоджено." if agreed else "Відмовлено.",
        reverse("request", args=[request_id]),
    )


@for_people
@require_POST
def withdraw(request: DeskRequest, request_id: int) -> HttpResponse:
    return act(
        request,
        lambda: requests.withdraw(request.actor, request_id, request.now),
        "Заявку відкликано.",
        reverse("request", args=[request_id]),
    )


# --- new services


def _visible_wishes(request: DeskRequest) -> QuerySet[ServiceRequest]:
    every = ServiceRequest.objects.select_related("asked_by", "decided_by")
    if request.actor.may_read_registers or requests.may_decide_on_services(
        request.actor, register.company()
    ):
        return every
    return every.filter(asked_by=request.actor.person)


@for_people
@require_http_methods(["GET", "POST"])
def wish(request: DeskRequest) -> HttpResponse:
    form = WishForm(register.company(), request.POST or None)
    if form.is_valid():
        try:
            made = requests.ask_for_service(
                request.actor, register.company(), form.wish(), request.now
            )
        except DeskError as error:
            form.add_error(None, str(error))
        else:
            return redirect("wish", made.pk)
    status = 422 if form.is_bound else 200
    return render(request, "desk/wish_form.html", {"form": form}, status=status)


@for_people
@require_GET
def show_wish(request: DeskRequest, wish_id: int) -> HttpResponse:
    one = _visible_wishes(request).filter(pk=wish_id).first()
    if one is None:
        raise NotFound("Такої заявки немає серед ваших.")
    decides = requests.may_decide_on_services(request.actor, register.company())
    shown = {"one": one, "decides": decides and one.asked_by_id != _pk(request)}
    return render(request, "desk/wish.html", shown)


def _pk(request: DeskRequest) -> int | None:
    return request.actor.person.pk if request.actor.person else None


@for_people
@require_POST
def decide_wish(request: DeskRequest, wish_id: int) -> HttpResponse:
    agreed = request.POST.get("agreed") == "yes"
    comment = text(request, "note")
    return act(
        request,
        lambda: requests.decide_on_service(
            request.actor, register.company(), wish_id, agreed, comment, request.now
        ),
        "Погоджено." if agreed else "Відмовлено.",
        reverse("wish", args=[wish_id]),
    )


@for_operators
@require_POST
def wish_registered(request: DeskRequest, wish_id: int) -> HttpResponse:
    service_id = text(request, "note")
    return act(
        request,
        lambda: requests.mark_registered(
            request.actor, register.company(), wish_id, service_id, request.now
        ),
        "Сервіс у реєстрі, людину сповіщено.",
        reverse("wish", args=[wish_id]),
    )
