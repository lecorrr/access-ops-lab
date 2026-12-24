"""Deliver the queued messages."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import F, Q

from accessops.ports import Chat, OutsideError, Unavailable
from accessops.registers.models import Notice

# A colleague who starts tomorrow has no chat account today, so patience is measured in days.
WAITS = [timedelta(minutes=minutes) for minutes in (1, 5, 15, 60, 240, 720, 1440)]
# After this long without a single answer something is wrong with the chat, or with us.
SILENT = timedelta(hours=1)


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
        except Unavailable as error:
            # The chat is down, and that says nothing about this reader: the try does not count, and
            # the others would only wait for the same silence. When it is back, all of them go out.
            again = now + WAITS[0]
            rows.update(problem=str(error), attempts=F("attempts") - 1, next_try_at=again)
            return Delivery(sent, failed + len(waiting))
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
        .order_by("-urgent", "created_at", "id")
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


def undelivered(now: datetime) -> int:
    """Given up on, or waiting for so long that a person should look at the chat."""
    lost = Q(attempts__gte=len(WAITS)) | Q(attempts=0, created_at__lt=now - SILENT)
    return Notice.objects.filter(lost, sent_at__isnull=True).count()
