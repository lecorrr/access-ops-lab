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
    """Send what is due. A message can arrive twice after a crash, and never gets lost silently."""
    sent = failed = 0
    for _ in range(limit):
        notice = _claim(now)
        if notice is None:
            break
        try:
            chat.send(notice.to, notice.text)
        except OutsideError as error:
            notice.problem = str(error)
            notice.save(update_fields=["problem"])
            failed += 1
        else:
            notice.sent_at = now
            notice.problem = ""
            notice.save(update_fields=["sent_at", "problem"])
            sent += 1
    return Delivery(sent, failed)


@transaction.atomic
def _claim(now: datetime) -> Notice | None:
    """Take one message and put its next try later, so that the network call holds no lock."""
    notice = (
        Notice.objects.select_for_update(skip_locked=True)
        .filter(sent_at__isnull=True, next_try_at__lte=now, attempts__lt=len(WAITS))
        .order_by("created_at", "id")
        .first()
    )
    if notice is None:
        return None
    notice.next_try_at = now + WAITS[notice.attempts]
    notice.attempts += 1
    notice.save(update_fields=["next_try_at", "attempts"])
    return notice


def undelivered() -> int:
    return Notice.objects.filter(sent_at__isnull=True, attempts__gte=len(WAITS)).count()
