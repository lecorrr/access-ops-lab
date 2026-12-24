"""The process that does the work: its loops, how it ends, and what it tells the monitoring."""

import os
import signal
import socket
import threading
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from accessops import runner
from accessops.registers.models import ControlRun, Incident, Notice, Order, OrderKind
from accessops.runner.loops import Work, run_loops, works
from accessops.usecases import incidents, orders
from accessops.usecases.base import tell
from tests.world import OPERATOR, World


def loop_table(world: World) -> dict[str, Work]:
    return {work.name: work for work in works(world.company, world.runbooks, world.outside)}


def test_everybody_finishes_and_goes_home_when_told() -> None:
    stop, beats = threading.Event(), dict[str, float]()
    done: list[str] = []

    def slow() -> None:
        stop.set()  # as if the signal came in the middle of the work
        time.sleep(0.05)
        done.append("a long copy")

    assert run_loops([Work("copies", 60, slow), Work("orders", 60, lambda: None)], stop, beats) == 0
    assert done == ["a long copy"]
    assert "copies" in beats


def test_a_loop_that_dies_ends_the_whole_process(caplog: pytest.LogCaptureFixture) -> None:
    """A runner with one dead loop looks healthy while nobody is told anything."""
    stop, beats = threading.Event(), dict[str, float]()

    def broken() -> None:
        raise ZeroDivisionError

    assert run_loops([Work("messages", 60, broken), Work("orders", 0, lambda: None)], stop, beats)
    assert "messages" not in beats
    assert [(one.levelname, one.message) for one in caplog.records] == [("CRITICAL", "a loop died")]


def test_a_long_duty_does_not_hold_up_the_others() -> None:
    stop, beats = threading.Event(), dict[str, float]()
    rounds: list[int] = []

    def quick() -> None:
        rounds.append(1)
        if len(rounds) == 5:
            stop.set()

    run_loops([Work("duties", 0, lambda: stop.wait(5)), Work("orders", 0.001, quick)], stop, beats)
    assert len(rounds) == 5


def test_the_message_loop_delivers_and_watches_the_monitoring(settled: World) -> None:
    clock = runner.loops.clock()
    tell("#it-desk", "Добрий день", clock)
    loop_table(settled)["messages"].do()
    assert [text for _, text in settled.chat.sent] == ["Добрий день"]
    # Nothing was heard yet, so the silence counts from now on.
    settled.now = clock
    settled.later(minutes=20)
    incidents.notice_silence(settled.company, settled.now)
    assert Incident.objects.get().alert == "MonitoringSilent"


def test_the_order_loop_carries_out_what_the_pages_ask_for(settled: World) -> None:
    orders.place(settled.actor(OPERATOR), OrderKind.BACK_UP, settled.now, "code", "")
    loop_table(settled)["orders"].do()
    assert Order.objects.get().status == "done"


@pytest.fixture
def signals() -> Iterator[None]:
    before = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    yield
    for number, handler in before.items():
        signal.signal(number, handler)


def _read(port: int) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as answer:
        return str(answer.read().decode())


@pytest.mark.django_db(transaction=True)
def test_the_whole_runner_does_its_first_round_tells_its_numbers_and_stops(
    tmp_path: Path, signals: None
) -> None:
    world = World(tmp_path)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    seen: list[str] = []

    def outsider() -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            time.sleep(0.2)
            try:
                page = _read(port)
            except OSError:
                continue
            if 'accessops_loop_beat_timestamp_seconds{loop="duties"}' in page:
                seen.append(page)
                break
        os.kill(os.getpid(), signal.SIGTERM)

    watcher = threading.Thread(target=outsider)
    watcher.start()
    assert runner.run(world.company, world.runbooks, world.outside, port) == 0
    watcher.join()
    assert 'accessops_control_overdue{control="people"} 0.0' in seen[0]
    done = ControlRun.objects.exclude(outcome="failed").values_list("control", flat=True)
    assert set(done) == {control.id for control in world.company.controls}
    assert not Notice.objects.filter(attempts__gt=0, sent_at__isnull=True).exists()
    with pytest.raises(OSError, match="refused"):
        _read(port)
