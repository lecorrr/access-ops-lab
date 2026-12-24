"""What the monitoring reads: the state of the registers in numbers."""

from datetime import UTC, datetime, timedelta

import pytest
from prometheus_client import CollectorRegistry, generate_latest

from accessops import __version__
from accessops.core.access import Account
from accessops.registers.models import Deadline, Notice, Order, OrderKind
from accessops.runner.metrics import DeskCollector
from accessops.usecases import notices, orders
from tests.world import OPERATOR, World


@pytest.fixture
def today(settled: World) -> World:
    """The collector looks at the real clock, so the world has to live by it too."""
    settled.now = datetime.now(UTC)
    return settled


def numbers(world: World) -> dict[str, float]:
    registry = CollectorRegistry(auto_describe=False)
    registry.register(DeskCollector(world.company, {"orders": 1700000000.0}))
    lines = generate_latest(registry).decode().splitlines()
    pairs = (line.rsplit(" ", 1) for line in lines if not line.startswith("#"))
    return {name.removeprefix("accessops_"): float(value) for name, value in pairs}


def test_the_state_of_the_desk_in_numbers(today: World) -> None:
    today.code.add_by_hand(Account("x9", "backdoor", "", "admin", active=True))
    today.reconcile("code")
    orders.place(today.actor(OPERATOR), OrderKind.BACK_UP, today.now - timedelta(minutes=7), "code")
    Notice.objects.create(
        to="#it-desk", text="Ніхто не почув", created_at=today.now, next_try_at=today.now,
        attempts=len(notices.WAITS), problem="Unavailable",
    )  # fmt: skip
    Deadline.objects.create(
        kind="domain", subject="test.example", ends_at=datetime(2027, 1, 1, tzinfo=UTC),
        checked_at=today.now,
    )  # fmt: skip
    given = numbers(today)
    assert given[f'build_info{{version="{__version__}"}}'] == 1
    assert given['loop_beat_timestamp_seconds{loop="orders"}'] == 1700000000
    assert given['findings_open{kind="unknown_account"}'] == 1
    assert given['control_overdue{control="backup"}'] == 1, "it was never done here"
    assert given['deadline_timestamp_seconds{kind="domain",subject="test.example"}'] == (
        datetime(2027, 1, 1, tzinfo=UTC).timestamp()
    )
    assert given["order_waits_seconds"] == pytest.approx(7 * 60, abs=30)
    assert given["notices_undelivered"] == 1


def test_nothing_waits_when_there_are_no_orders(today: World) -> None:
    assert not Order.objects.exists()
    assert numbers(today)["order_waits_seconds"] == 0


def test_a_copy_is_good_until_it_is_not(today: World) -> None:
    today.run_due()
    given = numbers(today)
    assert given['backup_bad{service="code"}'] == 0
    assert given['backup_taken_timestamp_seconds{service="code"}'] == pytest.approx(
        today.now.timestamp(), abs=60
    )
    assert given['control_overdue{control="backup"}'] == 0
