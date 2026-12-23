"""Two at the same time, with real transactions on the real engine."""

import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from django.db import IntegrityError, close_old_connections, connection

from accessops.registers.models import Approval, ControlRun, Envelope, Grant, Notice, Person
from accessops.usecases import envelopes, notices, requests
from accessops.usecases.base import DeskError, tell
from accessops.usecases.requests import Ask
from tests.world import DEPUTY, DEVELOPER, OWNER, SECURITY, World, forget_everything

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
