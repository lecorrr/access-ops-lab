"""Two at the same time, with real transactions on the real engine."""

import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from django.db import IntegrityError, close_old_connections, connection, transaction

from accessops.core.triage import Severity
from accessops.registers.models import (
    Approval,
    ControlRun,
    Envelope,
    Grant,
    Incident,
    Notice,
    Person,
)
from accessops.usecases import envelopes, incidents, notices, requests
from accessops.usecases.base import DeskError, tell
from accessops.usecases.incidents import Alert
from accessops.usecases.requests import Ask
from tests.world import DEPUTY, DEVELOPER, OPERATOR, OWNER, SECURITY, World, forget_everything

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def committed(tmp_path: Path) -> World:
    forget_everything()
    world = World(tmp_path)
    world.settle()
    return world


def at_once(*jobs: Callable[[], object]) -> list[object]:
    """Start all jobs together, each on its own connection; return results and errors."""
    results: list[object] = [None] * len(jobs)
    start = threading.Barrier(len(jobs))

    def run(number: int, job: Callable[[], object]) -> None:
        try:
            start.wait(timeout=5)
            results[number] = job()
        except DeskError as error:
            results[number] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(number, job)) for number, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
        assert not thread.is_alive(), "a job is stuck"
    close_old_connections()
    return results


def wait_for_queue(length: int) -> None:
    """Until so many others stand and wait for a lock."""
    asked = "SELECT count(*) FROM pg_locks WHERE NOT granted"
    deadline = time.monotonic() + 4  # they give up after 5
    with connection.cursor() as cursor:
        while cursor.execute(asked).fetchone() != (length,):
            assert time.monotonic() < deadline, f"there are never {length} who wait"
            time.sleep(0.01)


def test_an_envelope_clicked_twice_shows_the_password_once(committed: World) -> None:
    envelope = Envelope.objects.get(person__login=DEVELOPER, service="code")
    developer = committed.actor(DEVELOPER)

    def click() -> str:
        return envelopes.open_envelope(
            developer, committed.company, envelope.pk, committed.envelopes, committed.now
        )

    results = at_once(*[click] * 4)
    assert sum(isinstance(result, str) for result in results) == 1
    assert sum(isinstance(result, DeskError) for result in results) == 3


def test_the_owner_and_the_deputy_agree_at_the_same_moment(committed: World) -> None:
    request = requests.ask_for_access(
        committed.actor(DEVELOPER), committed.company, DEVELOPER, Ask("code", "admin", 2, "х"),
        committed.now,
    )  # fmt: skip

    def decide(login: str) -> Callable[[], object]:
        actor = committed.actor(login)
        return lambda: requests.decide(
            actor, committed.company, request.pk, True, "", committed.now
        )

    results = at_once(decide(OWNER), decide(DEPUTY))
    # One of them spoke for the owner; the other one's word was no longer needed.
    assert sum(isinstance(result, DeskError) for result in results) == 1
    assert Approval.objects.count() == 1
    assert not Grant.objects.filter(role="admin").exists()


def test_the_last_two_voices_at_once_open_one_grant(committed: World) -> None:
    request = requests.ask_for_access(
        committed.actor(DEVELOPER), committed.company, DEVELOPER, Ask("code", "admin", 2, "х"),
        committed.now,
    )  # fmt: skip
    actors = [committed.actor(login) for login in (OWNER, SECURITY)]
    at_once(
        *(
            lambda actor=actor: requests.decide(  # bound for each of them
                actor, committed.company, request.pk, True, "", committed.now
            )
            for actor in actors
        )
    )
    request.refresh_from_db()
    assert request.status == "approved"
    assert Grant.objects.filter(role="admin").count() == 1


def test_two_runners_share_the_work_and_repeat_nothing(committed: World) -> None:
    Notice.objects.all().delete()
    results = at_once(committed.run_due, committed.run_due)
    per_slot = [run.control for run in ControlRun.objects.filter(slot__isnull=False)]
    assert len(per_slot) == len(set(per_slot)) == len(committed.company.controls)
    assert sum(result for result in results if isinstance(result, int)) == (
        ControlRun.objects.count()
    )


def test_two_senders_send_every_message_once(committed: World) -> None:
    # Several readers, each with several messages, so that the senders have something to share.
    for number in range(60):
        tell(f"reader.{number % 12}", f"{number}", committed.now)

    def send() -> notices.Delivery:
        return notices.deliver(committed.chat, committed.now)

    at_once(send, send, send)
    lines = [int(line) for _, text in committed.chat.sent for line in text.splitlines()]
    assert sorted(lines) == list(range(60))


def test_a_person_joins_once_when_two_syncs_overlap(tmp_path: Path) -> None:
    forget_everything()
    world = World(tmp_path)

    def sync() -> object:
        try:
            return world.sync()
        except IntegrityError as error:
            return error

    at_once(sync, sync)
    assert Person.objects.count() == 7


def test_a_flood_is_closed_by_two_people_while_it_is_still_coming(committed: World) -> None:
    """Each of them locks all of it, from its other end, and so does the next report."""
    company, now, operator = committed.company, committed.now, committed.actor(OPERATOR)
    alerts = [
        Alert(f"f{number}", "CodeDown", True, Severity.CRITICAL, "code", "Код лежить.", "", "")
        for number in range(60)
    ]
    incidents.receive(company, alerts, now)
    numbers = list(Incident.objects.order_by("pk").values_list("pk", flat=True))
    in_the_way = threading.Event()

    def hold_the_middle() -> None:
        # Left alone, each of them is done in a millisecond and never meets the others.
        with transaction.atomic():
            Incident.objects.select_for_update().get(pk=numbers[30])
            in_the_way.set()
            wait_for_queue(3)

    def then(job: Callable[[], object]) -> Callable[[], object]:
        return lambda: in_the_way.wait(timeout=5) and job()

    def close(number: int, why: str) -> Callable[[], object]:
        return lambda: incidents.close_incident(operator, number, why, now, with_alike=True)

    results = at_once(
        then(close(numbers[0], "Диск.")),
        then(close(numbers[-1], "Мережа.")),
        then(lambda: incidents.receive(company, reversed(alerts), now)),
        hold_the_middle,
    )
    closed = Incident.objects.exclude(closed_at=None)
    assert closed.count() == 60
    assert sum(isinstance(result, DeskError) for result in results[:2]) == 1
    assert len(set(closed.values_list("what_it_was", flat=True))) == 1
    assert results[2] in {0, 60}, "either still the old ones, or all of them again"
