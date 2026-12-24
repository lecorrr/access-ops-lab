"""What the pages show to whom, and what their forms do."""

import io
import re

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accessops.core.access import Account
from accessops.registers.models import (
    AccessRequest,
    AccessStep,
    Envelope,
    Finding,
    Grant,
    Incident,
    Order,
    Review,
    ServiceRequest,
)
from accessops.usecases import by_hand
from accessops.usecases.base import RUNNER
from tests.web.conftest import Visit
from tests.web.test_door import CLOSED, address_of, undone
from tests.world import DEPUTY, DEVELOPER, OPERATOR, OWNER, SECURITY, SELLER, World, hr_row


def page(client: Client, name: str, /, *args: object) -> str:
    answer = client.get(reverse(name, args=args))
    assert answer.status_code == 200, (name, answer.status_code)
    return answer.content.decode()


def send(client: Client, name: str, /, *args: object, **data: object) -> str:
    """Send a form and return the page it leads to."""
    answer = client.post(reverse(name, args=args), data, follow=True)
    return answer.content.decode()


def status(client: Client, name: str, *args: object) -> int:
    return client.get(reverse(name, args=args)).status_code


NOWHERE = {
    "ask": ("nope",),
    "control": ("nope",),
    "ask-control": ("nope",),
    "runbook": ("nope",),
    "service": ("nope",),
    "person": ("nobody.here",),
    "request": (999_999,),
    "wish": (999_999,),
    "incident": (999_999,),
    "take-incident": (999_999,),
    "review": (999_999,),
    "decide": (999_999,),
    "withdraw": (999_999,),
    "accept-finding": (999_999,),
    "close-access": (999_999,),
    "finish-task": (999_999,),
    "give-back": (999_999,),
    "open-envelope": (999_999,),
    "rotate": ("crm-shared",),  # this one is replaced by a person
    "replaced": ("nope",),
    "back-up": ("chat",),  # nothing in there is copied
    "drill": ("chat",),
    "export": ("nope",),
}


@pytest.mark.parametrize("name", NOWHERE)
def test_what_does_not_exist_is_said_to_be_missing(settled: World, visit: Visit, name: str) -> None:
    address, client = reverse(name, args=NOWHERE[name]), visit(OPERATOR)
    answer = client.get(address)
    if answer.status_code == 405:
        answer = client.post(address, {"reason": "бо так", "until": "2027-01-31", "note": "x"})
    assert answer.status_code == 404


# --- whose data


def test_the_list_of_people_is_searched_and_split(settled: World, visit: Visit) -> None:
    operator = visit(OPERATOR)
    found = operator.get(reverse("people"), {"q": "Розробник"}).content.decode()
    assert DEVELOPER in found
    assert SELLER not in found
    assert operator.get(reverse("people"), {"state": "sleeping"}).status_code == 404


def test_a_card_is_for_its_owner_their_manager_and_the_desk(settled: World, visit: Visit) -> None:
    seen = {login: status(visit(login), "person", SELLER) for login in
            (SELLER, OWNER, SECURITY, OPERATOR, DEVELOPER, DEPUTY)}  # fmt: skip
    assert seen == {
        SELLER: 200,
        OWNER: 200,
        SECURITY: 200,
        OPERATOR: 200,
        DEVELOPER: 404,
        DEPUTY: 404,
    }


def test_a_request_is_for_who_asked_and_who_decides(busy: World, visit: Visit) -> None:
    waiting = AccessRequest.objects.get(person__login=SELLER)
    seen = {login: status(visit(login), "request", waiting.pk) for login in
            (SELLER, OWNER, DEPUTY, OPERATOR, DEVELOPER)}  # fmt: skip
    assert seen == {SELLER: 200, OWNER: 200, DEPUTY: 200, OPERATOR: 200, DEVELOPER: 404}


def test_a_review_is_for_its_two_reviewers_and_the_desk(busy: World, visit: Visit) -> None:
    code = Review.objects.get(service="code")
    seen = {login: status(visit(login), "review", code.pk) for login in
            (OWNER, DEPUTY, SECURITY, SELLER)}  # fmt: skip
    assert seen == {OWNER: 200, DEPUTY: 200, SECURITY: 200, SELLER: 404}


def test_an_incident_is_for_the_desk_and_the_second_line(busy: World, visit: Visit) -> None:
    down = Incident.objects.get(alert="CodeDown")
    assert down.escalated_to == OWNER
    seen = {login: status(visit(login), "incident", down.pk) for login in
            (OPERATOR, OWNER, DEPUTY, SELLER)}  # fmt: skip
    assert seen == {OPERATOR: 200, OWNER: 200, DEPUTY: 200, SELLER: 404}


def test_who_has_an_account_is_shown_only_to_who_answers_for_the_service(
    busy: World, visit: Visit
) -> None:
    shown = {login: "Кому відкрито" in page(visit(login), "service", "code") for login in
             (OWNER, DEPUTY, SECURITY, SELLER)}  # fmt: skip
    assert shown == {OWNER: True, DEPUTY: True, SECURITY: True, SELLER: False}


def test_the_second_line_can_write_what_it_did(busy: World, visit: Visit) -> None:
    down = Incident.objects.get(alert="CodeDown")
    said = send(visit(OWNER), "note-incident", down.pk, note="перезапустили після оновлення")
    assert "перезапустили після оновлення" in said
    assert (
        visit(SELLER).post(reverse("note-incident", args=[down.pk]), {"note": "?"}).status_code
        == 403
    )


# --- first passwords


def envelope_of(login: str, service: str) -> Envelope:
    return Envelope.objects.get(person__login=login, service=service, opened_at=None)


def test_a_first_password_is_shown_to_its_owner_once(settled: World, visit: Visit) -> None:
    mine = envelope_of(DEVELOPER, "code")
    password = settled.code.passwords[settled.code.account(DEVELOPER).external_id]
    address = reverse("open-envelope", args=[mine.pk])
    assert visit(SELLER).post(address).status_code == 404
    assert visit(OPERATOR).post(address).status_code == 404

    client = visit(DEVELOPER)
    first = client.post(address)
    assert password in first.content.decode()
    assert "no-store" in first["Cache-Control"]
    second = client.post(address)
    assert second.status_code == 404
    assert password not in second.content.decode()


def test_an_operator_hands_over_only_the_password_for_signing_in(
    settled: World, visit: Visit
) -> None:
    client = visit(OPERATOR)
    password = settled.login.passwords[settled.login.account(SELLER).external_id]
    assert password in send(client, "hand-over-password", envelope_of(SELLER, "login").pk)
    other = client.post(reverse("hand-over-password", args=[envelope_of(DEVELOPER, "code").pk]))
    assert other.status_code == 403


# --- requests


def test_access_is_asked_for_and_decided_on_the_pages(settled: World, visit: Visit) -> None:
    seller = visit(SELLER)
    assert "розробник" in page(seller, "ask", "code")
    said = send(seller, "ask", "code", person=SELLER, role="developer", days=5, reason="звіт")
    made = AccessRequest.objects.get()
    assert f"Заявка №{made.pk}" in said
    assert (made.role, made.days, made.reason) == ("developer", 5, "звіт")

    assert "Ваше рішення" not in said
    assert "Ваше рішення" in page(visit(OWNER), "request", made.pk)
    send(visit(OWNER), "decide", made.pk, agreed="yes", note="")
    assert Grant.objects.get(request=made).role == "developer"


def test_a_refused_form_keeps_what_was_typed(settled: World, visit: Visit) -> None:
    form = {"person": SELLER, "role": "admin", "days": 100, "reason": "дуже довга історія"}
    answer = visit(SELLER).post(reverse("ask", args=["code"]), form)
    text = answer.content.decode()
    assert answer.status_code == 422
    assert "не довше ніж на 14" in text
    assert "дуже довга історія" in text
    assert not AccessRequest.objects.exists()


@pytest.mark.parametrize(
    "wrong", [{"role": "root"}, {"person": OWNER}, {"days": 0}, {"days": "x"}, {"reason": ""}]
)
def test_a_form_takes_only_what_it_offers(
    wrong: dict[str, object], settled: World, visit: Visit
) -> None:
    right = {"person": SELLER, "role": "developer", "days": 5, "reason": "звіт"}
    answer = visit(SELLER).post(reverse("ask", args=["code"]), right | wrong)
    assert answer.status_code == 422
    assert not AccessRequest.objects.exists()


def test_every_label_of_a_form_looks_the_same(settled: World, visit: Visit) -> None:
    for name, args in (("ask", ["code"]), ("new-wish", [])):
        text = page(visit(SELLER), name, *args)
        labels = re.findall(r"<(?:label|legend)[^>]*>([^<]+)</(?:label|legend)>", text)
        assert len(labels) > 3
        assert not [one for one in labels if one.rstrip().endswith(":")]


def test_a_manager_asks_for_the_team_and_an_operator_for_anybody(
    settled: World, visit: Visit
) -> None:
    def offered(login: str) -> set[str]:
        text = page(visit(login), "ask", "code")
        return {one for one in (OWNER, DEVELOPER, SELLER, SECURITY) if f'value="{one}"' in text}

    assert offered(SELLER) == {SELLER}
    assert offered(OWNER) == {OWNER, DEVELOPER, SELLER}
    assert offered(OPERATOR) == {OWNER, DEVELOPER, SELLER, SECURITY}


def test_a_refusal_needs_a_reason_and_says_so_beside_the_request(busy: World, visit: Visit) -> None:
    waiting = AccessRequest.objects.get(person__login=SELLER)
    assert "Напишіть, чому відмовляєте." in send(
        visit(OWNER), "decide", waiting.pk, agreed="no", note=" "
    )
    waiting.refresh_from_db()
    assert waiting.status == AccessRequest.Status.WAITING


def test_a_new_service_is_asked_for_agreed_and_registered(settled: World, visit: Visit) -> None:
    form = {"name": "Дошка", "what_for": "схеми", "kind_of_data": "internal", "people_count": 5,
            "monthly_price": "20.00", "currency": "USD"}  # fmt: skip
    send(visit(SELLER), "new-wish", **form)
    wish = ServiceRequest.objects.get()
    assert (wish.name, wish.data, str(wish.monthly_price)) == ("Дошка", "internal", "20.00")
    assert "20,00" in page(visit(SECURITY), "wish", wish.pk)
    send(visit(SECURITY), "decide-wish", wish.pk, agreed="yes", note="")
    assert "Такого сервісу" not in send(visit(OPERATOR), "wish-registered", wish.pk, note="crm")
    wish.refresh_from_db()
    assert (wish.status, wish.service) == ("registered", "crm")


# --- reviews


def test_a_review_saves_what_was_chosen_even_if_it_is_too_early_to_sign(
    busy: World, visit: Visit
) -> None:
    code = Review.objects.get(service="code")
    first, *rest = code.items.exclude(person__login=OWNER)
    owner = visit(OWNER)
    said = send(owner, "decide-review", code.pk, **{f"item-{first.pk}": "close", "sign": "yes"})
    assert "Збережено." in said
    assert "Лишилося рядків без рішення" in said
    first.refresh_from_db()
    assert first.decision == "close"

    send(owner, "decide-review", code.pk, **{f"item-{one.pk}": "keep" for one in rest})
    own = code.items.filter(person__login=OWNER)
    send(visit(DEPUTY), "decide-review", code.pk, **{f"item-{one.pk}": "keep" for one in own})
    assert "Перегляд підписано." in send(owner, "decide-review", code.pk, sign="yes")
    first.grant.refresh_from_db()
    assert first.grant.closed_at is not None


def test_nobody_decides_in_a_review_about_rows_of_another_one(busy: World, visit: Visit) -> None:
    code = Review.objects.get(service="code")
    other = Review.objects.get(service="crm").items.exclude(person__login=OWNER)[0]
    answer = visit(OWNER).post(
        reverse("decide-review", args=[code.pk]), {f"item-{other.pk}": "keep"}
    )
    assert answer.status_code == 404
    other.refresh_from_db()
    assert other.decision == ""


# --- the desk's work


def test_a_found_account_is_closed_by_an_order_and_not_by_the_page(
    busy: World, visit: Visit
) -> None:
    stranger = Finding.objects.get(service="code", kind="unknown_account", status="open")
    said = send(visit(OPERATOR), "close-access", stranger.pk)
    assert "Доручено закрити." in said
    assert busy.code.account("stranger").active
    order = Order.objects.get(kind="close_found")
    assert (order.status, order.subject, order.asked_by) == ("waiting", str(stranger.pk), OPERATOR)
    assert "Це вже доручено" in send(visit(OPERATOR), "close-access", stranger.pk)


def test_the_user_list_of_a_service_settles_its_tasks(busy: World, visit: Visit) -> None:
    task = AccessStep.objects.get(service="crm", status="open")
    email = busy.person(SELLER).email
    csv = (
        "login,email,role,active,last_seen\n"
        "old,old@else.example,manager,true,\n"
        f"m.prodazh,{email},manager,true,2026-12-20\n"
    )
    file = io.BytesIO(csv.encode())
    file.name = "users.csv"
    said = send(visit(OPERATOR), "upload-users", "crm", users=file)
    assert "звірено з реєстром" in said
    task.refresh_from_db()
    assert task.status != "open"


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"", "порожній"),
        (b"\xff\xfe\x00", "UTF-8"),
        (b"login\nx\n", "потрібні такі колонки"),
        (b"x" * (2 * 1024 * 1024 + 1), "завеликий"),
    ],
)
def test_a_broken_user_list_changes_nothing_and_says_why(
    content: bytes, reason: str, busy: World, visit: Visit
) -> None:
    file = io.BytesIO(content)
    file.name = "users.csv"
    said = send(visit(OPERATOR), "upload-users", "crm", users=file)
    assert reason in said
    assert AccessStep.objects.filter(service="crm", status="open").count() == 1


def test_a_note_has_a_limit(busy: World, visit: Visit) -> None:
    down = Incident.objects.get(alert="CodeDown")
    answer = visit(OPERATOR).post(reverse("note-incident", args=[down.pk]), {"note": "x" * 2001})
    assert answer.status_code == 409
    assert "Задовгий текст" in answer.content.decode()


def test_a_form_returns_only_to_our_own_pages(busy: World, visit: Visit) -> None:
    task = AccessStep.objects.filter(status="open")[0]
    ours = reverse("service", args=["crm"])
    for asked, leads_to in (
        (ours, ours),
        ("https://evil.example/", reverse("tasks")),
        ("//evil.example/", reverse("tasks")),
        ("/\\evil.example", reverse("tasks")),
    ):
        with undone():
            answer = visit(OPERATOR).post(
                reverse("finish-task", args=[task.pk]), {"note": "", "back": asked}
            )
        assert answer["Location"] == leads_to


# --- speed


def test_no_page_asks_more_questions_when_there_are_more_rows(busy: World, visit: Visit) -> None:
    client = visit(OPERATOR)

    def questions() -> dict[str, int]:
        counted = {}
        for name in CLOSED:
            address = address_of(name)
            with CaptureQueriesContext(connection) as asked:
                if client.get(address).status_code == 200:
                    counted[name] = len(asked)
        return counted

    before = questions()
    _grow(busy)
    after = questions()
    slower = {name: (before[name], after[name]) for name in before if after[name] > before[name]}
    assert slower == {}
    assert max(after.values()) < 40


def _grow(world: World) -> None:
    """Eight more developers with everything that comes with them, and more strangers."""
    for number in range(20, 28):
        name = f"Новий{chr(1052 + number)} Розробник"
        world.hr.people[f"E{number}"] = hr_row(number, name, "Розробка", "Розробник", "E1")
        world.code.add_by_hand(Account(f"s{number}", f"s{number}", "", "admin", active=True))
    seller = hr_row(30, "Нова Продавчиня", "Продажі", "Менеджер", "E1")
    world.hr.people["E30"] = seller
    world.sync()
    world.bring_up_to_date()
    for service in world.outside.services:
        world.reconcile(service, confirmed=True)
    by_hand.plan(RUNNER, world.company, "crm", world.now)
