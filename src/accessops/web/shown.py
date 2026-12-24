"""What several pages share: acting and coming back, paging, and what every template sees."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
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


def act(
    request: DeskRequest, do: Callable[[], object], said: str, back_to: str, then: str = ""
) -> HttpResponse:
    """Do what a form asks for and return to a page that says how it went.

    A refusal with a reason belongs beside the form. "There is no such thing" and "not yours"
    are pages of their own. `then` is where to go instead when all went well.
    """
    try:
        do()
    except NotFound, NotAllowed:
        raise
    except DeskError as error:
        messages.error(request, str(error))
        return redirect(back_to)
    messages.success(request, said)
    return redirect(then or back_to)


def back(request: HttpRequest, otherwise: str, field: str = "back") -> str:
    """Where the form was, or where it wants to go next, if it says so and the address is ours."""
    address = request.POST.get(field, "")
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
    rest: str  # the number of the last row, after which the list goes on; empty at its end


def page_of[Row: Model](
    rows: QuerySet[Row],
    order: Sequence[str],
    after: str,
    size: int = PAGE,
    ways: Sequence[Q] = (Q(),),
) -> Page[Row]:
    """A part of a long list: what follows the row with the number `after`.

    It is found by key, because an OFFSET reads everything that it skips. The number of a row
    ends the order, so that rows which are equal otherwise are neither missed nor shown twice.

    `ways` are conditions of which a row meets one, each with an index of its own. The first rows
    of them all are among the first rows of each, so nobody has to go through the rest.
    """
    keys = (*order, "-pk" if order[-1].startswith("-") else "pk")
    if after:
        rows = rows.filter(_after(rows.model, keys, after))
    first, *others = (rows.filter(way).order_by(*keys)[: size + 1] for way in ways)
    found = list(first.union(*others).order_by(*keys)[: size + 1] if others else first)
    return Page(found[:size], str(found[size - 1].pk) if len(found) > size else "")


def _after(model: type[Model], keys: Sequence[str], number: str) -> Q:
    """Everything that follows this row: later by the first key, or equal there and later by the
    second, and so on."""
    columns = [key.removeprefix("-") for key in keys]
    row = (
        model._default_manager.filter(pk=number).values(*columns).first()
        if number.isdecimal()
        else None
    )
    if row is None:
        raise NotFound("Такої сторінки списку немає.")
    later, equal = Q(), Q()
    for key, column in zip(keys, columns, strict=True):
        later |= equal & Q(**{f"{column}__{'lt' if key.startswith('-') else 'gt'}": row[column]})
        equal &= Q(**{column: row[column]})
    # Said again for the index: from alternatives alone PostgreSQL cannot tell where to begin, and
    # reads the whole list up to this row.
    here = "lte" if keys[0].startswith("-") else "gte"
    return Q(**{f"{columns[0]}__{here}": row[columns[0]]}) & later
