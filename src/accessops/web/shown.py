"""What several pages share: acting and coming back, paging, and what every template sees."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.contrib import messages
from django.db.models import Model, Q, QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.utils.functional import SimpleLazyObject
from django.utils.http import url_has_allowed_host_and_scheme

from accessops import __version__
from accessops.registers.models import Person
from accessops.usecases.base import CONSOLE, RUNNER
from accessops.usecases.errors import DeskError, NotAllowed, NotFound
from accessops.web import register
from accessops.web.door import DeskRequest

PAGE = 50
TEXT_LIMIT = 2000


def desk(request: HttpRequest) -> dict[str, Any]:
    """For every template. A refused request has no actor, so its page shows no menu."""
    return {
        "company": register.company(),
        "actor": getattr(request, "actor", None),
        "now": getattr(request, "now", None),
        "names": SimpleLazyObject(names),
        "version": __version__,
    }


def names() -> dict[str, str]:
    """How a page calls whoever did something. Logins are for the journal and for searching."""
    people = dict(Person.objects.values_list("login", "full_name"))
    return {RUNNER.login: "служба", CONSOLE.login: "адміністратор сервера", **people}


def act(request: DeskRequest, do: Callable[[], object], said: str, back_to: str) -> HttpResponse:
    """Do what a form asks for and return to a page that says how it went.

    A refusal with a reason belongs beside the form. "There is no such thing" and "not yours"
    are pages of their own.
    """
    try:
        do()
    except NotFound, NotAllowed:
        raise
    except DeskError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, said)
    return redirect(back_to)


def back(request: HttpRequest, otherwise: str) -> str:
    """Where the form was, if it says so and the address is ours."""
    address = request.POST.get("back", "")
    ours = url_has_allowed_host_and_scheme(address, allowed_hosts=None)
    return address if address and ours else otherwise


def text(request: HttpRequest, name: str) -> str:
    """One line or a note from a form."""
    value = request.POST.get(name, "").strip()
    if len(value) > TEXT_LIMIT:
        raise DeskError(f"Задовгий текст: {len(value)} знаків, можна {TEXT_LIMIT}.")
    return value


@dataclass(frozen=True, slots=True)
class Page[Row: Model]:
    rows: list[Row]
    older: str  # the value of ?before= that continues the list; empty at its end


def newest_first[Row: Model](
    rows: QuerySet[Row], moment: str, before: str, size: int = PAGE
) -> Page[Row]:
    """A page of a list that only grows, found by key and not by counting rows from the start."""
    if before:
        at, _, number = before.rpartition(".")
        try:
            limit, key = datetime.fromisoformat(at), int(number)
            if limit.tzinfo is None:
                raise ValueError("a moment without its time zone")
        except ValueError as error:
            raise NotFound("Такої сторінки списку немає.") from error
        rows = rows.filter(Q(**{f"{moment}__lt": limit}) | Q(**{moment: limit, "pk__lt": key}))
    found = list(rows.order_by(f"-{moment}", "-pk")[: size + 1])
    shown = found[:size]
    older = f"{getattr(shown[-1], moment).isoformat()}.{shown[-1].pk}" if len(found) > size else ""
    return Page(shown, older)
