import logging
import signal
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import close_old_connections, connection
from prometheus_client import CollectorRegistry, start_http_server

from accessops.company import Company, Runbook
from accessops.ports import Outside
from accessops.runner.metrics import DeskCollector
from accessops.usecases import incidents, notices, orders
from accessops.usecases.controls import run_due
from accessops.usecases.duties import duties

log = logging.getLogger(__name__)


def clock() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Work:
    """Something to do over and over, in a thread with a database connection of its own."""

    name: str
    pause_seconds: float
    do: Callable[[], object]


def works(company: Company, runbooks: Mapping[str, Runbook], outside: Outside) -> list[Work]:
    """Three loops, so that a long backup delays neither an alert nor an operator's order."""
    table = duties(company, runbooks, outside, clock)

    def messages() -> None:
        incidents.notice_silence(company, clock())
        incidents.escalate_unanswered(company, clock())
        notices.deliver(outside.chat, clock())

    return [
        Work("messages", 5, messages),
        Work("orders", 2, lambda: orders.carry_out(company, outside, clock)),
        Work("duties", 15, lambda: run_due(company, table, clock)),
    ]


class Loop(threading.Thread):
    def __init__(self, work: Work, stop: threading.Event, beats: dict[str, float]) -> None:
        super().__init__(name=work.name)
        self._work = work
        self._stop_all = stop
        self._beats = beats
        self.died = False

    def run(self) -> None:
        try:
            while not self._stop_all.is_set():
                close_old_connections()
                self._work.do()
                self._beats[self.name] = time.time()
                self._stop_all.wait(self._work.pause_seconds)
        except Exception:
            # A dead loop ends the process, and the supervisor starts a fresh one. Going on
            # without it would look healthy while nobody is told and nothing is closed.
            log.critical("a loop died", exc_info=True, extra={"loop": self.name})
            self.died = True
        finally:
            connection.close()
            self._stop_all.set()


def run_loops(all_works: Sequence[Work], stop: threading.Event, beats: dict[str, float]) -> int:
    """Run until `stop`, let everybody finish what they are doing, and return an exit code."""
    loops = [Loop(work, stop, beats) for work in all_works]
    for loop in loops:
        loop.start()
    stop.wait()
    for loop in loops:
        loop.join()
    return int(any(loop.died for loop in loops))


def run(
    company: Company, runbooks: Mapping[str, Runbook], outside: Outside, metrics_port: int
) -> int:
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    beats: dict[str, float] = {}
    registry = CollectorRegistry(auto_describe=False)
    registry.register(DeskCollector(company, beats))
    server, _ = start_http_server(metrics_port, registry=registry)
    log.info("the runner is up", extra={"services": len(company.services), "port": metrics_port})
    try:
        return run_loops(works(company, runbooks, outside), stop, beats)
    finally:
        server.shutdown()
        server.server_close()
        log.info("the runner is down")
