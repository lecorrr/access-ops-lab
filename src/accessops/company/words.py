"""The register in Ukrainian words, the same on the pages and in the generated document."""

from typing import Final

from accessops.company.models import SeatPlan, ServiceRole
from accessops.core.money import Money
from accessops.core.timetable import WEEKDAYS, AtTime, Every, Timetable

TOGETHER: Final = "\u00a0"  # a space at which a line does not break

KINDS: Final = {"saas": "хмарний сервіс", "self-hosted": "на наших серверах"}
DATA: Final = {"personal": "персональні", "internal": "внутрішні", "public": "відкриті"}
CRITICALITY: Final = {"high": "висока", "normal": "звичайна", "low": "низька"}
VOICES: Final = {"owner": "власник сервісу", "security": "безпека"}
DAYS: Final = {
    "daily": "щодня",
    "workdays": "робочими днями",
    "quarter": "першого робочого дня кварталу",
} | dict(
    zip(
        WEEKDAYS,
        ("щопонеділка", "щовівторка", "щосереди", "щочетверга", "щоп'ятниці", "щосуботи",
         "щонеділі"),
        strict=True,
    )
)  # fmt: skip


def plural(number: int, words: str) -> str:
    """`5, "день,дні,днів"` -> `днів`."""
    one, few, many = words.split(",")
    tens, units = abs(number) % 100, abs(number) % 10
    if units == 1 and tens != 11:
        return one
    return few if 2 <= units <= 4 and not 12 <= tens <= 14 else many


def count(number: int, words: str) -> str:
    """`5, "день,дні,днів"` -> `5 днів`."""
    return f"{number}{TOGETHER}{plural(number, words)}"


def timetable(when: Timetable) -> str:
    """`workdays 09:05` -> `робочими днями, 09:05`. The page of a test shows every form."""
    if isinstance(when, Every):
        return f"кожні {int(when.interval.total_seconds()) // 60}{TOGETHER}хв"
    assert isinstance(when, AtTime)  # noqa: S101 - there are two kinds
    rule = when.text.rpartition(" ")[0]
    words = DAYS.get(rule) or f"{rule.removeprefix('day ')}-го числа"
    return f"{words}, {when.at:%H:%M}"


def approval(role: ServiceRole) -> str:
    return " і ".join(VOICES[voice] for voice in role.approval) or "погодження не потрібне"


def longest(role: ServiceRole) -> str:
    return count(role.max_days, "день,дні,днів") if role.max_days else "без строку"


def price(plan: SeatPlan) -> str:
    """`7,20 USD за місце на місяць, куплено 38 місць`"""
    amount = Money(plan.price, plan.currency)
    period = "рік" if plan.per == "year" else "місяць"
    if plan.seats is None:
        return f"{amount} за всіх на {period}"
    return f"{amount} за місце на {period}, куплено {count(plan.seats, 'місце,місця,місць')}"
