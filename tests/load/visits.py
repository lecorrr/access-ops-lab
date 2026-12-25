"""Visitors who come at the same time, and how long each of them waits for a page."""

import math
import random
import resource
import socket
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import cycle, islice

import httpx

from tests.day.people import Colleague

# What people open, and how often out of a hundred times.
EVERYBODY = {
    "/": 30, "/mine/": 20, "/services/": 15, "/services/{service}/": 10, "/requests/": 10,
    "/services/{service}/ask/": 5, "/runbooks/": 5, "/people/{me}/": 5,
}  # fmt: skip
OPERATORS = {
    "/": 25, "/people/": 10, "/people/?q={somebody}": 10, "/people/{somebody}/": 15,
    "/requests/": 5, "/findings/": 10, "/tasks/": 5, "/envelopes/": 5, "/incidents/": 5,
    "/journal/": 5, "/controls/": 5,
}  # fmt: skip
SERVICES = ("gitea", "grafana", "mattermost", "design", "crm")

# Where a request can stop and leave the other side waiting: nothing yet, its head, its body.
UNFINISHED = (
    b"",
    b"GET / HTTP/1.1\r\nHost: localhost\r\nCookie: half-of-",
    b"POST /requests/ HTTP/1.1\r\nHost: localhost\r\nContent-Length: 1000\r\n\r\nhalf-of-",
)


@dataclass(frozen=True, slots=True)
class Look:
    """One page that one visitor opened."""

    page: str
    seconds: float
    problem: str = ""


@dataclass(frozen=True, slots=True)
class Waits:
    """How long a number of looks took, in milliseconds."""

    looks: int
    failed: int
    half: float
    most: float  # 95 of 100
    longest: float

    @classmethod
    def of(cls, looks: Sequence[Look]) -> Waits:
        good = sorted(look.seconds * 1000 for look in looks if not look.problem)
        return cls(
            len(looks), len(looks) - len(good),
            share_of(good, 0.5), share_of(good, 0.95), share_of(good, 1),
        )  # fmt: skip


def share_of(ordered: Sequence[float], share: float) -> float:
    """The wait that this share of them did not exceed: one that really happened."""
    return ordered[max(math.ceil(share * len(ordered)), 1) - 1] if ordered else math.nan


def look(who: Colleague, page: str, path: str) -> Look:
    """Open a page the way a browser does, to its last byte."""
    started = time.perf_counter()
    try:
        address, answer = who.browser.fetch(f"{who.desk}{path}")
    except httpx.HTTPError as error:
        return Look(page, time.perf_counter() - started, type(error).__name__)
    seconds = time.perf_counter() - started
    problem = ""
    if answer.status_code != 200:
        problem = str(answer.status_code)
    elif not address.startswith(f"{who.desk}{path.partition('?')[0]}"):
        problem = f"sent to {address[:60]}"
    return Look(page, seconds, problem)


def stay(
    who: Colleague, pages: Mapping[str, int], logins: Sequence[str], reads_seconds: float,
    closing: threading.Event,
) -> list[Look]:  # fmt: skip
    """Open one page after another, and read each for a while."""
    chance = random.Random(who.login)
    looks: list[Look] = []
    # Nobody comes in step with the others.
    pause = chance.uniform(0, reads_seconds)
    while not closing.wait(pause):
        page = chance.choices(list(pages), list(pages.values()))[0]
        path = page.format(
            service=chance.choice(SERVICES), me=who.login, somebody=chance.choice(logins)
        )
        looks.append(look(who, page, path))
        pause = chance.uniform(0.5, 1.5) * reads_seconds
    return looks


def visit(
    people: Sequence[Colleague], operators: Sequence[Colleague], reads_seconds: float,
    seconds: float,
) -> list[Look]:  # fmt: skip
    """Everybody at once for this long."""
    closing = threading.Event()
    logins = [who.login for who in people]
    crowd = [(who, EVERYBODY) for who in people] + [(who, OPERATORS) for who in operators]
    with ThreadPoolExecutor(len(crowd)) as pool:
        stays = [
            pool.submit(stay, who, pages, logins, reads_seconds, closing) for who, pages in crowd
        ]
        # A visitor who breaks down is a fault of this test. It ends it, and is not just missing.
        wait(stays, timeout=seconds, return_when=FIRST_EXCEPTION)
        closing.set()
    return [one for looks in stays for one in looks.result()]


def allow_connections(count: int) -> None:
    """Ask for more than the 1,024 open files that a terminal on a desktop begins with.

    Every program may do that, up to a second limit, which is far higher.
    """
    needed = count + 100  # with what is open anyway
    allowed, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(allowed, needed), most))
    except ValueError:
        raise SystemExit(
            f"this needs {count} connections, and the terminal allows {most} at most: ulimit -Hn"
        ) from None


@contextmanager
def unfinished(address: str, count: int) -> Iterator[None]:
    """So many visitors who begin to ask for something and never get to the end of it."""
    url = httpx.URL(address)
    lines: list[socket.socket] = []
    try:
        for said in islice(cycle(UNFINISHED), count):
            lines.append(socket.create_connection((url.host, url.port or 80), timeout=10))
            lines[-1].sendall(said)
        yield
    finally:
        for line in lines:
            line.close()
