"""Deliver the queued messages."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction

from accessops.ports import Chat, OutsideError
from accessops.registers.models import Notice

# A colleague who starts tomorrow has no chat account today, so patience is measured in days.
WAITS = [timedelta(minutes=minutes) for minutes in (1, 5, 15, 60, 240, 720, 1440)]


@dataclass(frozen=True, slots=True)
class Delivery:
    sent: int
    failed: int


def deliver(chat: Chat, now: datetime, limit: int = 100) -> Delivery:
    """Send what is due, everything that waits for one reader in one post.

    A message can arrive twice after a crash, and never gets lost silently.
    """
    sent = failed = 0
    for _ in range(limit):
        waiting = _claim(now, limit)
        if not waiting:
            break
        rows = Notice.objects.filter(pk__in=[notice.pk for notice in waiting])
        try:
            chat.send(waiting[0].to, _one_post([notice.text for notice in waiting]))
        except OutsideError as error:
            rows.update(problem=str(error))
            failed += len(waiting)
        else:
            rows.update(sent_at=now, problem="")
            sent += len(waiting)
    return Delivery(sent, failed)


@transaction.atomic
def _claim(now: datetime, limit: int) -> list[Notice]:
    """Take the messages of one reader and put their next try later, so that the network call
    holds no lock."""
    due = (
        Notice.objects.select_for_update(skip_locked=True)
        .filter(sent_at__isnull=True, next_try_at__lte=now, attempts__lt=len(WAITS))
        .order_by("created_at", "id")
    )
    first = due.first()
    if first is None:
        return []
    waiting = list(due.filter(to=first.to)[:limit])
    for notice in waiting:
        notice.next_try_at = now + WAITS[notice.attempts]
        notice.attempts += 1
    Notice.objects.bulk_update(waiting, ["next_try_at", "attempts"])
    return waiting


def _one_post(texts: list[str]) -> str:
    # A list has to be closed by an empty line, or the next message becomes a part of it.
    return ("\n\n" if any("\n" in text for text in texts) else "\n").join(texts)


def undelivered() -> int:
    return Notice.objects.filter(sent_at__isnull=True, attempts__gte=len(WAITS)).count()
