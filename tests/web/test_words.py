"""How the pages word what the registers hold."""

import pytest

from accessops.core.timetable import parse
from accessops.registers.models import Deadline, Finding
from accessops.usecases import upkeep
from accessops.web.shown import names
from accessops.web.templatetags.desk import brief, count, size, timetable
from tests.web.conftest import Visit
from tests.web.test_pages import page
from tests.world import OPERATOR, World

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
