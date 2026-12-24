"""How the pages word things. Ids that the register no longer has are shown as they are."""

import json
import re
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from django import template
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.timezone import get_current_timezone, localtime

from accessops.core.deadlines import days_left
from accessops.core.money import Money
from accessops.core.timetable import WEEKDAYS, AtTime, Every, Timetable
from accessops.registers.models import Person
from accessops.web import register as sources

register = template.Library()  # the name Django looks for
TOGETHER = "\u00a0"  # a space at which a line does not break


@register.filter
def moment(value: datetime | None) -> str:
    return localtime(value).strftime(f"%d.%m.%Y{TOGETHER}%H:%M") if value else "—"


@register.filter
def day(value: datetime | None) -> str:
    return localtime(value).strftime("%d.%m.%Y") if value else "—"


@register.filter
def count(number: int, words: str) -> str:
    """`5|count:"день,дні,днів"` -> `5 днів`."""
    one, few, many = words.split(",")
    tens, units = abs(number) % 100, abs(number) % 10
    if units == 1 and tens != 11:
        word = one
    elif 2 <= units <= 4 and not 12 <= tens <= 14:
        word = few
    else:
        word = many
    return f"{number}{TOGETHER}{word}"


@register.simple_tag(takes_context=True)
def left(context: dict[str, Any], ends_at: datetime) -> str:
    """How far away a date is, in days of the company's calendar."""
    days = days_left(ends_at, context["now"], get_current_timezone())
    if days == 0:
        return "сьогодні"
    words = count(abs(days), "день,дні,днів")
    return f"через{TOGETHER}{words}" if days > 0 else f"{words}{TOGETHER}тому"


@register.filter
def money(amount: Decimal, currency: str) -> str:
    return str(Money(amount, currency))


@register.filter
def size(size_bytes: int) -> str:
    amount = float(size_bytes)
    for unit in ("Б", "КБ", "МБ"):
        if amount < 1024:
            return f"{amount:.0f}{TOGETHER}{unit}"
        amount /= 1024
    return f"{amount:.1f}{TOGETHER}ГБ".replace(".", ",")


@register.filter
def service(service_id: str) -> str:
    known = {one.id: one.name for one in sources.company().services}
    return known.get(service_id, service_id)


@register.simple_tag
def role(service_id: str, role_id: str) -> str:
    company = sources.company()
    try:
        return company.service(service_id).role(role_id).name
    except KeyError:
        return role_id


@register.filter
def control(control_id: str) -> str:
    known = {one.id: one.name for one in sources.company().controls}
    return known.get(control_id, control_id)


@register.filter
def credential(credential_id: str) -> str:
    known = {one.id: one.name for one in sources.company().credentials}
    return known.get(credential_id, credential_id)


DAYS = {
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


@register.filter
def timetable(when: Timetable) -> str:
    """`workdays 09:05` -> `робочими днями, 09:05`. The page of a test shows every form."""
    if isinstance(when, Every):
        return f"кожні {int(when.interval.total_seconds()) // 60}{TOGETHER}хв"
    assert isinstance(when, AtTime)  # noqa: S101 - there are two kinds
    rule = when.text.rpartition(" ")[0]
    words = DAYS.get(rule) or f"{rule.removeprefix('day ')}-го числа"
    return f"{words}, {when.at:%H:%M}"


TONES = {
    "good": ("passed", "done", "approved", "registered", "closed", "keep"),
    "warn": ("attention", "waiting", "asked", "running", "warning", "accepted", "open"),
    "bad": ("failed", "refused", "critical", "close"),
}


@register.simple_tag
def badge(value: str, words: str) -> SafeString:
    """A state in words. The colour repeats what the words say and never replaces them."""
    tone = next((tone for tone, values in TONES.items() if value in values), "plain")
    return format_html('<span class="badge {}">{}</span>', tone, words)


@register.filter
def pairs(values: Mapping[str, object]) -> list[tuple[str, object]]:
    """In a template `values.items` is the value under the key "items", if there is one."""
    return list(values.items())


@register.filter
def brief(value: object) -> str:
    """A long digest by its beginning, as restic shows it. The journal keeps it whole."""
    words = str(value)
    return f"{words[:8]}…" if re.fullmatch(r"[0-9a-f]{40,}", words) else words


@register.filter
def pretty(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


@register.filter
def pick(values: Mapping[str, object], key: str) -> object:
    """`names|pick:login`: the value, or the key itself when there is none."""
    return values.get(key, key)


@register.simple_tag(takes_context=True)
def who(context: dict[str, Any], person: Person) -> SafeString:
    """A name, which leads to the card for those who may open it."""
    actor = context["actor"]
    if actor is None or not actor.may_read_registers:
        return format_html("{}", person.full_name)
    return format_html(
        '<a href="{}">{}</a>', reverse("person", args=[person.login]), person.full_name
    )


@register.simple_tag(takes_context=True)
def nav(context: dict[str, Any], route: str, words: str) -> SafeString:
    address, here = reverse(route), context["request"].path
    current = here == address if address == "/" else here.startswith(address)
    if current:
        return format_html('<a href="{}" aria-current="page">{}</a>', address, words)
    return format_html('<a href="{}">{}</a>', address, words)


@register.inclusion_tag("desk/button.html", takes_context=True)
def button(
    context: dict[str, Any],
    words: str,
    route: str,
    *args: object,
    note: str = "",
    tone: str = "",
) -> dict[str, Any]:
    """A form with one button, and with one field if `note` names it."""
    return {
        "words": words,
        "address": reverse(route, args=args),
        "note": note,
        "tone": tone,
        "back": context["request"].get_full_path(),
    }
