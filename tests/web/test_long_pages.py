"""The pages of a company that has grown: read in parts, whole, and by somebody with a browser."""

import re
from collections.abc import Callable
from datetime import timedelta
from html import unescape

import pytest
from django.db.models import Model, QuerySet
from django.urls import reverse

from accessops.core.triage import Severity
from accessops.registers.models import (
    AccessStep,
    Envelope,
    Finding,
    Grant,
    Incident,
    KnownAccount,
    Person,
    Review,
    ReviewItem,
)
from accessops.usecases import incidents, reviews
from accessops.usecases.incidents import Alert
from tests.web.conftest import Visit
from tests.web.test_pages import page, send
from tests.world import DEPUTY, DEVELOPER, OPERATOR, OWNER, World

Hire = Callable[[int], list[Person]]


@pytest.fixture
def hire(settled: World) -> Hire:
    """Developers by the hundred, each with a row in every register. Hiring them the usual way
    would take the tests minutes."""

    def many(count: int) -> list[Person]:
        now = settled.now
        people = Person.objects.bulk_create(
            Person(
                employee_id=f"C{number}",
                login=f"osoba.n{number:04}",
                full_name=f"Особа {number:04}",
                email=f"osoba.n{number:04}@test.example",
                department="Розробка",
                position="Розробник",
                manager=settled.person(OWNER),
                start_date=now.date() + timedelta(days=number % 3),
            )
            for number in range(count)
        )
        Grant.objects.bulk_create(
            Grant(
                person=one,
                service="code",
                role="developer",
                source="standard",
                because="команда",
                opened_at=now,
            )
            for one in people
        )
        KnownAccount.objects.bulk_create(
            KnownAccount(
                service="code",
                external_id=one.login,
                login=one.login,
                role="developer",
                active=number % 4 > 0,
                person=one,
                first_seen_at=now,
                checked_at=now,
            )
            for number, one in enumerate(people)
        )
        AccessStep.objects.bulk_create(
            AccessStep(
                person=one,
                service="crm",
                kind="create",
                role="manager",
                cause="granted",
                by_hand=True,
                status="open",
                opened_at=now,
                due_at=now + timedelta(hours=number // 7),
            )
            for number, one in enumerate(people)
        )
        Envelope.objects.bulk_create(
            Envelope(person=one, service="login", sealed_at=now, expires_at=now + timedelta(days=3))
            for one in people
        )
        Finding.objects.bulk_create(
            Finding(
                kind=("unknown_account", "not_approved")[number % 2],
                service="code",
                subject=one.login,
                detail=f"Знахідка про {one.login}",
                person=one,
                opened_at=now + timedelta(seconds=number // 9),
                seen_at=now,
            )
            for number, one in enumerate(people)
        )
        return people

    return many


def the_link(text: str, words: str, anchor: str = "after") -> str:
    found = re.search(rf'<a href="([^"]+#{anchor})">{words}</a>', text)
    return unescape(found[1]) if found else ""


def section(text: str, anchor: str) -> str:
    return text.split(f'id="{anchor}"', 1)[1].split("</section>", 1)[0]


@pytest.mark.parametrize(
    ("name", "args", "query", "anchor"),
    [
        ("people", (), "?q=osoba", "after"),
        ("tasks", (), "?service=crm", "after"),
        ("envelopes", (), "?q=osoba", "after"),
        ("findings", (), "", "after"),
        ("service", ("code",), "", "grants"),
        ("service", ("code",), "", "accounts"),
        ("service", ("code",), "", "findings"),
    ],
)
def test_a_long_list_is_read_in_parts_and_nobody_is_missed(
    hire: Hire, visit: Visit, name: str, args: tuple[str, ...], query: str, anchor: str
) -> None:
    hire(120)
    client, address = visit(OPERATOR), reverse(name, args=args) + query
    seen: list[str] = []
    while address:
        text = client.get(address).content.decode()
        rows = dict.fromkeys(re.findall(r"osoba\.n\d{4}", section(text, anchor)))
        assert 0 < len(rows) <= 50
        seen += rows
        address = the_link(text, "(?:Далі|Інші знахідки)", anchor)
    assert len(seen) == len(set(seen)) == 120


def test_every_service_shows_its_most_urgent_tasks_and_leads_to_the_rest(
    hire: Hire, visit: Visit
) -> None:
    hire(120)
    client = visit(OPERATOR)
    text = page(client, "tasks")
    waiting = AccessStep.objects.filter(status="open").order_by("due_at", "id")
    assert re.findall(r"([\w.]+)@test\.example", text) == [
        one.person.login for one in waiting.select_related("person")[:10]
    ]
    total = waiting.count()
    assert f'<a href="?service=crm">Усі {total}, найтерміновіші спершу</a>' in text
    assert f"{total}\xa0завдан" in client.get(reverse("tasks") + "?service=crm").content.decode()
    assert client.get(reverse("tasks") + "?service=nope").status_code == 404


def test_the_person_at_the_desk_is_found_by_name(hire: Hire, visit: Visit) -> None:
    hire(120)
    text = visit(OPERATOR).get(reverse("envelopes"), {"q": "особа 0077"}).content.decode()
    waiting = section(text, "after")
    assert "Особа 0077" in waiting
    assert waiting.count("Показати пароль") == 1


def test_the_list_of_people_counts_what_each_of_them_uses(settled: World, visit: Visit) -> None:
    text = page(visit(OPERATOR), "people")
    services = {role.split(":")[0] for role in settled.roles(DEVELOPER)}
    row = text.split(f"<code>{DEVELOPER}</code>")[1].split("</tr>")[0]
    assert f'<td class="number">{len(services)}</td>' in row
    assert "7\xa0людей" in text


def test_the_rest_of_a_list_keeps_what_was_chosen(hire: Hire, visit: Visit) -> None:
    hire(120)
    client = visit(OPERATOR)
    first = client.get(reverse("people"), {"state": "coming", "q": "Особа"}).content.decode()
    address = the_link(first, "Далі")
    assert address
    second = client.get(address).content.decode()
    assert 'value="Особа"' in second
    assert '<option value="coming" selected>' in second


@pytest.mark.parametrize(
    ("name", "query", "rows"),
    [
        ("tasks", "service=crm&", AccessStep.objects.order_by("due_at", "pk")),
        ("envelopes", "", Envelope.objects.order_by("person__start_date", "person__full_name")),
        ("findings", "", Finding.objects.order_by("kind", "opened_at", "pk")),
    ],
)
def test_a_page_whose_rows_are_all_done_leads_back_to_the_others(
    hire: Hire, visit: Visit, name: str, query: str, rows: QuerySet[Model]
) -> None:
    hire(3)
    last = rows.last()
    assert last is not None
    text = visit(OPERATOR).get(f"{reverse(name)}?{query}after={last.pk}").content.decode()
    assert "Показати спочатку" in section(text, "after")


# --- a review of everybody


@pytest.fixture
def long_review(settled: World, hire: Hire) -> Callable[[int], Review]:
    def opened(count: int) -> Review:
        hire(count)
        reviews.open_reviews(settled.actor(OPERATOR), settled.company, settled.now)
        return Review.objects.get(service="code")

    return opened


def chosen_on(text: str, decision: str = "keep") -> dict[str, str]:
    """What a browser sends when somebody has gone through the whole page."""
    return dict.fromkeys(re.findall(r'type="radio" name="(item-\d+)"', text), decision)


def test_a_review_of_more_rows_than_a_form_can_hold_is_saved(
    long_review: Callable[[int], Review], visit: Visit
) -> None:
    """Django takes a thousand fields and refuses the form that has one more."""
    review, client = long_review(1010), visit(OWNER)
    text = page(client, "review", review.pk)
    said = send(client, "decide-review", review.pk, **chosen_on(text))
    assert "Збережено." in said
    assert review.items.filter(decision="keep").count() == len(chosen_on(text))


def test_a_long_review_is_gone_through_page_by_page_and_signed(
    long_review: Callable[[int], Review], visit: Visit
) -> None:
    review, client = long_review(120), visit(OWNER)
    address, pages = reverse("review", args=[review.pk]), 0
    while address:
        text, pages = client.get(address).content.decode(), pages + 1
        further = re.search(r'name="then" value="([^"]+)"', text)
        data = chosen_on(text) | {"back": address}
        if further is None:
            break
        answer = client.post(
            reverse("decide-review", args=[review.pk]), data | {"then": unescape(further[1])}
        )
        address = answer["Location"]
        assert address == unescape(further[1])
    assert pages == 3
    # The last page has the button that signs, and the owner's own row is still open.
    assert "Лишилося рядків без рішення: 1." in send(
        client, "decide-review", review.pk, **data, sign="yes"
    )
    deputy = visit(DEPUTY)
    left = deputy.get(reverse("review", args=[review.pk]) + "?left=yes").content.decode()
    assert "Без рішення: 1 із" in left
    assert len(chosen_on(left)) == 1
    said = send(deputy, "decide-review", review.pk, **chosen_on(left), sign="yes")
    assert "Перегляд підписано." in said
    assert not ReviewItem.objects.filter(review=review, decision="").exists()


def test_a_review_leads_only_to_our_own_pages(
    long_review: Callable[[int], Review], visit: Visit
) -> None:
    review, client = long_review(3), visit(OWNER)
    for field in ("then", "back"):
        answer = client.post(
            reverse("decide-review", args=[review.pk]), {field: "https://evil.example/"}
        )
        assert answer["Location"] == reverse("review", args=[review.pk])


# --- a flood of alerts


def many_alerts(world: World, count: int) -> None:
    incidents.receive(
        world.company,
        [
            Alert(f"f{number}", "CodeDown", True, Severity.CRITICAL, "code", "Код лежить.", "", "")
            for number in range(count)
        ],
        world.now,
    )


@pytest.mark.parametrize("where", ["today", "incidents"])
def test_a_flood_is_one_line(settled: World, visit: Visit, where: str) -> None:
    many_alerts(settled, 30)
    text = page(visit(OPERATOR), where)
    assert text.count("Код лежить.") == 1
    assert "і ще 29 таких самих" in text


def test_the_owner_of_a_service_sees_the_flood_on_its_page(settled: World, visit: Visit) -> None:
    many_alerts(settled, 30)
    text = section(page(visit(OWNER), "service", "code"), "findings")
    assert text.count("Код лежить.") == 1
    assert "і ще 29 таких самих" in text


def test_a_flood_is_taken_from_the_first_page_and_closed_from_its_own(
    settled: World, visit: Visit
) -> None:
    many_alerts(settled, 30)
    client = visit(OPERATOR)
    form = re.search(
        r'<form[^>]*action="([^"]+/take/)">(?:(?!</form>).)*Взяти всі', page(client, "today")
    )
    assert form is not None
    assert 'name="alike" value="yes"' in form[0]
    client.post(form[1], {"alike": "yes"})
    assert set(Incident.objects.values_list("taken_by__login", flat=True)) == {OPERATOR}

    one = Incident.objects.earliest("pk")
    text = page(client, "incident", one.pk)
    assert "ще 29 відкрито" in text
    assert "Закрити всі такі самі" in text
    said = send(client, "close-incident", one.pk, note="Диск.", alike="yes")
    assert "Закрито разом із такими самими." in said
    assert not Incident.objects.filter(closed_at=None).exists()


def test_one_incident_of_a_kind_offers_nothing_for_all(settled: World, visit: Visit) -> None:
    many_alerts(settled, 1)
    text = page(visit(OPERATOR), "incident", Incident.objects.get().pk)
    assert "такі самі" not in text
    assert 'name="alike"' not in text
