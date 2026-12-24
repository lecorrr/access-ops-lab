"""Who may open a page. A page without a rule is closed.

Every view carries one of four rules, and this middleware is the only place that checks them.
What a person may do to one particular request, incident or review is decided in the use case,
because the same action can also come from somewhere else.
"""

import logging
from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode

from accessops.ports import OutsideError
from accessops.registers.models import DeskUser
from accessops.usecases.base import Actor
from accessops.usecases.errors import DeskError, NotAllowed, NotFound
from accessops.usecases.who import actor_for
from accessops.web import register

log = logging.getLogger(__name__)

View = Callable[..., HttpResponseBase]


class DeskRequest(HttpRequest):
    """What a view receives once the door has let the request in."""

    user: DeskUser  # nobody else gets through
    actor: Actor
    now: datetime
    trace: str


class Rule(StrEnum):
    ANYONE = "anyone"  # signing in, the health check, the hook with its own key
    PERSON = "person"  # whoever works here
    READER = "reader"  # auditors and operators
    OPERATOR = "operator"


def _marked(rule: Rule) -> Callable[[View], View]:
    def mark(view: View) -> View:
        view.rule = rule  # type: ignore[attr-defined]  # read below and by the tests
        return view

    return mark


for_anyone = _marked(Rule.ANYONE)
for_people = _marked(Rule.PERSON)
for_readers = _marked(Rule.READER)
for_operators = _marked(Rule.OPERATOR)


def _allows(rule: Rule | None, actor: Actor) -> bool:
    match rule:
        case Rule.PERSON:
            return True
        case Rule.READER:
            return actor.may_read_registers
        case Rule.OPERATOR:
            return actor.is_operator
    return False


class Door:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        request.now = register.now()  # type: ignore[attr-defined]  # one moment for the whole page
        with timezone.override(register.company().about.timezone):
            return self.get_response(request)

    def process_view(
        self, request: DeskRequest, view: View, args: Any, kwargs: Any
    ) -> HttpResponseBase | None:
        rule = getattr(view, "rule", None)
        if rule is Rule.ANYONE:
            return None
        if not request.user.is_authenticated:
            return _sign_in_first(request)
        try:
            user = request.user
            request.actor = actor_for(register.company(), user.login, user.groups, request.now)
            if not _allows(rule, request.actor):
                raise NotAllowed("Ця сторінка не для вашої ролі.")
        except NotAllowed as error:
            return self.process_exception(request, error)
        return None

    def process_exception(self, request: DeskRequest, error: Exception) -> HttpResponse | None:
        """A refusal is a page with a reason. Anything unexpected goes on as error 500."""
        match error:
            case NotFound():
                status = 404
            case NotAllowed():
                status = 403
                log.warning("refused", extra={"login": _login(request), "path": request.path})
            case DeskError():
                status = 409
            case OutsideError():
                status = 503
                log.error("a service did not help", extra={"problem": str(error)})
                error = DeskError("Потрібний сервіс зараз не відповідає. Спробуйте за хвилину.")
            case _:
                return None
        return render(request, "desk/refused.html", {"why": str(error)}, status=status)


def _login(request: HttpRequest) -> str:
    return request.user.login if isinstance(request.user, DeskUser) else ""


def _sign_in_first(request: HttpRequest) -> HttpResponseBase:
    if request.method not in {"GET", "HEAD"}:
        # The answer to a form cannot wait for a sign-in: what was typed would be lost silently.
        why = "Сеанс закінчився. Увійдіть знову й повторіть."
        return render(request, "desk/refused.html", {"why": why}, status=401)
    query = urlencode({"next": request.get_full_path()})
    return redirect(f"{reverse('oidc_authentication_init')}?{query}")
