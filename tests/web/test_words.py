"""How the pages word what the registers hold."""

import pytest

from accessops.company.words import count, timetable
from accessops.core.timetable import parse
from accessops.registers.models import Deadline, Finding, Person
from accessops.usecases import upkeep
from accessops.web.shown import names
from accessops.web.templatetags.desk import brief, size
from tests.web.conftest import Visit
from tests.web.test_pages import page
from tests.world import OPERATOR, World, hr_row

SPACE = "\u00a0"


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("every 30 min", "кожні 30 хв"),
        ("daily 08:40", "щодня, 08:40"),
        ("workdays 09:05", "робочими днями, 09:05"),
        ("wed 11:00", "щосереди, 11:00"),
        ("day 15 10:00", "15-го числа, 10:00"),
        ("quarter 10:00", "першого робочого дня кварталу, 10:00"),
    ],
)
def test_a_timetable_reads_as_people_say_it(text: str, words: str) -> None:
    assert timetable(parse(text)).replace(SPACE, " ") == words


@pytest.mark.parametrize(
    ("number", "words"),
    [(0, "днів"), (1, "день"), (2, "дні"), (5, "днів"), (11, "днів"), (12, "днів"), (21, "день"),
     (22, "дні"), (111, "днів")],
)  # fmt: skip
def test_the_word_follows_the_number(number: int, words: str) -> None:
    assert count(number, "день,дні,днів") == f"{number}{SPACE}{words}"


def test_a_long_digest_is_shown_by_its_beginning() -> None:
    assert brief("3f9a2b1c" + "0" * 56) == "3f9a2b1c…"
    assert brief("звичайний довгий текст, у якому нема чого скорочувати") == (
        "звичайний довгий текст, у якому нема чого скорочувати"
    )
    assert size(1536) == f"2{SPACE}КБ"


def test_pages_call_people_by_name(busy: World, visit: Visit) -> None:
    owner = Deadline.objects.filter(kind="subscription")[0].owner
    assert names()["runner"] == "служба"
    shown = page(visit(OPERATOR), "deadlines")
    assert names()[owner] in shown
    assert owner not in shown


def test_names_are_sorted_as_the_alphabet_goes(world: World) -> None:
    """By code points Є, І and Ї come before А."""
    for number, name in enumerate(("Їжак Їжаков", "Ірина Інна", "Єва Єрмак", "Анна Ант"), 40):
        world.hr.people[f"E{number}"] = hr_row(number, name, "Продажі", "Менеджер")
    world.sync()
    sorted_names = [person.full_name for person in Person.objects.all()]
    ours = [name for name in sorted_names if name in {"Їжак Їжаков", "Єва Єрмак", "Анна Ант"}]
    assert ours == ["Анна Ант", "Єва Єрмак", "Їжак Їжаков"]
    assert sorted_names.index("Ірина Інна") < sorted_names.index("Їжак Їжаков")


def test_a_day_counted_twice_is_one_row_of_the_history(busy: World, visit: Visit) -> None:
    for hours in (1, 1, 24):
        busy.later(hours=hours)
        upkeep.audit_seats(busy.actor(OPERATOR), busy.company, busy.now)
    history = page(visit(OPERATOR), "costs").split("Як змінювалося")[1]
    assert history.count(f"1{SPACE}200,00{SPACE}UAH") == 2, "two days, although counted four times"


def test_the_costs_page_says_which_lists_nobody_has_seen(busy: World, visit: Visit) -> None:
    before = page(visit(OPERATOR), "costs")
    assert "Список користувачів ще не звіряли: CRM" in before
    assert f"<b>0,00{SPACE}UAH</b> можна не платити" in before
    busy.later(minutes=1)
    upkeep.audit_seats(busy.actor(OPERATOR), busy.company, busy.now)
    after = page(visit(OPERATOR), "costs")
    assert "ще не звіряли" not in after
    assert f"<b>800,00{SPACE}UAH</b> можна не платити" in after


def test_accepting_a_finding_says_until_when(busy: World, visit: Visit) -> None:
    waiting = Finding.objects.filter(status="open")
    assert waiting.exists()
    days = busy.company.policy.accept_findings_for_days
    until = busy.later(days=days)
    busy.later(days=-days)
    assert f"Прийняти до {until:%d.%m.%Y}" in page(visit(OPERATOR), "findings")
