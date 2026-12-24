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

from accessops.company import words
from accessops.company.words import TOGETHER
from accessops.core.deadlines import days_left
from accessops.core.money import Money
from accessops.registers.models import Person
from accessops.web import register as sources
from accessops.web.shown import Page

register = template.Library()  # the name Django looks for

register.filter("word", words.plural)
register.filter("count", words.count)
register.filter("timetable", words.timetable)
register.filter("approval", words.approval)
register.filter("longest", words.longest)
register.filter("price", words.price)


@register.filter
def moment(value: datetime | None) -> str:
    return localtime(value).strftime(f"%d.%m.%Y{TOGETHER}%H:%M") if value else "—"


@register.filter
def day(value: datetime | None) -> str:
    return localtime(value).strftime("%d.%m.%Y") if value else "—"


@register.simple_tag(takes_context=True)
def left(context: dict[str, Any], ends_at: datetime) -> str:
    """How far away a date is, in days of the company's calendar."""
    days = days_left(ends_at, context["now"], get_current_timezone())
    if days == 0:
        return "сьогодні"
    far = words.count(abs(days), "день,дні,днів")
    return f"через{TOGETHER}{far}" if days > 0 else f"{far}{TOGETHER}тому"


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


@register.simple_tag(takes_context=True)
def rest_of(context: dict[str, Any], page: Page[Any], name: str = "after") -> str:
    """The address where a long list goes on; empty at its end. Whatever else is chosen on the
    page stays chosen."""
    if not page.rest:
        return ""
    request = context["request"]
    query = request.GET.copy()
    query[name] = page.rest
    return f"{request.path}?{query.urlencode()}#{name}"


@register.simple_tag(takes_context=True)
def more(
    context: dict[str, Any], page: Page[Any], words: str = "Далі", name: str = "after"
) -> SafeString:
    """The link to the rest of a long list."""
    address = rest_of(context, page, name)
    return format_html('<p><a href="{}">{}</a></p>', address, words) if address else SafeString()


@register.inclusion_tag("desk/button.html", takes_context=True)
def button(
    context: dict[str, Any],
    words: str,
    route: str,
    *args: object,
    note: str = "",
    tone: str = "",
    also: str = "",
) -> dict[str, Any]:
    """A form with one button, with one field if `note` names it, and with one thing said by the
    button itself if `also` names that."""
    return {
        "words": words,
        "address": reverse(route, args=args),
        "note": note,
        "tone": tone,
        "also": also,
        "back": context["request"].get_full_path(),
    }
