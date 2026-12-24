"""Every address, visited by everybody who should and who should not get in."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from django.db import transaction
from django.test import Client
from django.urls import URLPattern, reverse

from accessops.registers.models import (
    AccessRequest,
    AccessStep,
    Envelope,
    Finding,
    Grant,
    Incident,
    JournalEntry,
    Order,
    Review,
    ServiceRequest,
)
from accessops.web import urls
from accessops.web.door import Rule
from tests.web.conftest import Visit
from tests.world import DEVELOPER, OPERATOR, SECURITY, SELLER, World

ROUTES = {str(route.name): route for route in urls.urlpatterns}
CLOSED = [name for name, route in ROUTES.items() if route.callback.rule is not Rule.ANYONE]  # type: ignore[attr-defined]  # the first test below proves it is there


def rule_of(name: str) -> Rule:
    rule: Rule = ROUTES[name].callback.rule  # type: ignore[attr-defined]
    return rule


def address_of(name: str) -> str:
    """The address with something that exists in each of its places."""
    route: URLPattern = ROUTES[name]
    pattern = str(route.pattern)
    samples: dict[str, Any] = {
        "service_id": "code",
        "slug": "general",
        "login": DEVELOPER,
        "credential_id": "code-desk",
        "control_id": "backup",
        "name": "access",
        "grant_id": lambda: Grant.objects.filter(source="request")[0].pk,
        "envelope_id": lambda: Envelope.objects.filter(person__login=DEVELOPER)[0].pk,
        "request_id": lambda: AccessRequest.objects.filter(person__login=SELLER)[0].pk,
        "wish_id": lambda: ServiceRequest.objects.all()[0].pk,
        "finding_id": lambda: Finding.objects.filter(status="open")[0].pk,
        "task_id": lambda: AccessStep.objects.filter(status="open")[0].pk,
        "review_id": lambda: Review.objects.filter(service="code")[0].pk,
        "incident_id": lambda: Incident.objects.filter(closed_at=None)[0].pk,
    }
    names = re.findall(r"<\w+:(\w+)>", pattern)
    values = [samples[one]() if callable(samples[one]) else samples[one] for one in names]
    return reverse(name, args=values)


def test_every_address_has_a_rule_and_the_open_ones_are_known_by_name() -> None:
    without = [name for name, route in ROUTES.items() if not hasattr(route.callback, "rule")]
    assert without == []
    assert ROUTES.keys() - set(CLOSED) == {
        "alerts",
        "health",
        "signed-out",
        "oidc_authentication_init",
        "oidc_authentication_callback",
        "oidc_logout",
    }


@contextmanager
def undone() -> Iterator[None]:
    """What one visit changes must not decide how the next one ends."""
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


# The walks below collect everything that is wrong: a rule is rarely broken in one place only.


def test_nobody_gets_in_without_signing_in(busy: World) -> None:
    stranger, wrong = Client(), []
    for name in CLOSED:
        address = address_of(name)
        asked, sent = stranger.get(address), stranger.post(address)
        to_sign_in = asked.status_code == 302 and asked["Location"].startswith("/oidc/sign-in/")
        if not to_sign_in or sent.status_code != 401:
            wrong.append((name, asked.status_code, sent.status_code))
    assert wrong == []


@pytest.mark.parametrize("login", [SELLER, SECURITY, OPERATOR])
def test_every_address_keeps_its_rule(login: str, busy: World, visit: Visit) -> None:
    """A person from sales, an auditor and an operator knock at every door."""
    may = {
        SELLER: {Rule.PERSON},
        SECURITY: {Rule.PERSON, Rule.READER},
        OPERATOR: {Rule.PERSON, Rule.READER, Rule.OPERATOR},
    }[login]
    client, wrong = visit(login), []
    for name in CLOSED:
        address = address_of(name)
        for method in (client.get, client.post):
            with undone():
                answer = method(address)
            # A use case may refuse too, for one request or one review. That is another refusal.
            at_the_door = "не для вашої ролі" in answer.content.decode()
            if answer.status_code >= 500 or at_the_door == (rule_of(name) in may):
                wrong.append((name, method.__name__, answer.status_code))
    assert wrong == []


def test_every_page_opens_for_an_operator(busy: World, visit: Visit) -> None:
    client, wrong, opened = visit(OPERATOR), [], 0
    for name in CLOSED:
        page = client.get(address_of(name))
        if page.status_code == 405:
            continue  # an action, not a page
        opened += 1
        text = page.content.decode()
        leaked = [mark for mark in LEAKS if mark in text]
        if page.status_code != 200 or leaked:
            wrong.append((name, page.status_code, leaked))
    assert wrong == []
    assert opened > 25


# What a template shows when something in it is not what its author thought.
LEAKS = ("None", "Decimal(", "datetime.", "<Model", " object at 0x", "{{", "{%")


def test_an_action_never_happens_on_get(busy: World, visit: Visit) -> None:
    """A link or a prefetch must not change anything."""
    client = visit(OPERATOR)

    def everything() -> list[object]:
        entries = JournalEntry.objects.exclude(action="exported").count()
        grants = list(Grant.objects.order_by("pk").values_list("pk", "closed_at"))
        return [
            entries,
            grants,
            Order.objects.count(),
            Envelope.objects.filter(opened_at=None).count(),
        ]

    before = everything()
    for name in CLOSED:
        client.get(address_of(name))
    assert everything() == before


def test_a_form_without_its_token_is_refused(busy: World, visit: Visit) -> None:
    strict = Client(enforce_csrf_checks=True)
    strict.cookies = visit(OPERATOR).cookies
    answer = strict.post(reverse("hand-over-shift"))
    assert answer.status_code == 403
    assert "Сторінка застаріла" in answer.content.decode()
