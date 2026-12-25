"""The load test is believed when it says that all is well, so its own arithmetic is checked."""

import csv
import math
import re
import resource
import socket
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest

from accessops.core.logins import LOGIN
from tests.day.lab import ROOT, Lab
from tests.day.people import Memory
from tests.day.story import Story
from tests.load.crowd import grown
from tests.load.scenes import Load
from tests.load.visits import (
    EVERYBODY,
    OPERATORS,
    UNFINISHED,
    Look,
    Waits,
    allow_connections,
    share_of,
    unfinished,
)

SINCE = date(2026, 12, 28)


def staff() -> list[dict[str, str]]:
    with (ROOT / "stack/hr/seed.csv").open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def test_the_company_grows_to_the_size_that_was_asked_for() -> None:
    before = staff()
    table = grown(before, 2000, SINCE)
    assert table[: len(before)] == before, "nobody who works there is touched"
    assert sum(not row["last_day"] for row in table) == 2000
    ids = {row["employee_id"] for row in table}
    logins = [row["email"].partition("@")[0] for row in table]
    assert len(ids) == len(set(logins)) == len(table)
    assert all(LOGIN.fullmatch(login) for login in logins)
    assert all(row["manager_id"] in ids for row in table[len(before) :])


def test_a_company_that_has_grown_can_grow_further_and_never_shrinks() -> None:
    small = grown(staff(), 100, SINCE)
    assert grown(small, 100, SINCE) == grown(small, 50, SINCE) == small
    large = grown(small, 250, SINCE)
    assert large[: len(small)] == small
    assert len({row["email"] for row in large}) == len(large)


def test_more_people_than_there_are_names_are_refused() -> None:
    with pytest.raises(SystemExit, match="more people at most, asked for 99966"):
        grown(staff(), 100_000, SINCE)


@pytest.mark.parametrize(
    ("share", "wait"), [(0.0, 1), (0.05, 1), (0.5, 10), (0.51, 11), (0.95, 19), (1, 20)]
)
def test_a_share_of_the_waits_is_one_that_somebody_had(share: float, wait: int) -> None:
    assert share_of(range(1, 21), share) == wait
    assert math.isnan(share_of([], share))


def test_a_page_that_failed_quickly_does_not_make_the_desk_look_quick() -> None:
    looks = [Look("/", 0.2), Look("/", 0.001, "500"), Look("/", 0.4)]
    assert Waits.of(looks) == Waits(looks=3, failed=1, half=200, most=400, longest=400)
    assert math.isnan(Waits.of([Look("/", 60, "ReadTimeout")]).half)


@pytest.mark.parametrize("pages", [EVERYBODY, OPERATORS])
def test_the_shares_of_the_pages_are_shares_of_a_hundred(pages: dict[str, int]) -> None:
    assert sum(pages.values()) == 100
    assert {word for page in pages for word in re.findall(r"{(\w+)}", page)} <= {
        "service", "me", "somebody",
    }  # fmt: skip


@pytest.fixture
def terminal() -> Iterator[int]:
    """One that lets a program open 256 files at once, and how many it may ask for."""
    allowed, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, most))
    yield most
    resource.setrlimit(resource.RLIMIT_NOFILE, (allowed, most))


def test_a_crowd_asks_for_as_many_connections_as_it_keeps(terminal: int) -> None:
    allow_connections(300)
    with socket.create_server(("127.0.0.1", 0), backlog=300) as server:
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        with unfinished(address, 300):
            pass
    allow_connections(10)
    assert resource.getrlimit(resource.RLIMIT_NOFILE)[0] > 300, "never fewer than before"


def test_a_crowd_that_is_too_large_for_the_terminal_does_not_begin(terminal: int) -> None:
    with pytest.raises(SystemExit, match=f"{terminal} at most"):
        allow_connections(terminal)


def test_a_crowd_that_is_interrupted_at_the_door_loses_no_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An envelope opens only once, and new passwords for two thousand people take an hour."""
    lab = Lab()
    monkeypatch.setattr(lab, "table", lambda question: [["ann", "f"], ["bob", "f"], ["cid", "f"]])
    load = Load(lab, Story(lab.company.about.timezone), Memory(tmp_path / "day.json"), 3)

    def open_envelope(login: str) -> str:
        if login == "cid":
            raise KeyboardInterrupt
        return f"for {login}"

    monkeypatch.setattr(load.door, "first_password", open_envelope)
    with pytest.raises(KeyboardInterrupt):
        load.everybody_signs_in()
    load.close()
    lab.http.close()
    next_time = Memory(tmp_path / "day.json")
    kept = [next_time.get(login, "password") for login in ("ann", "bob", "cid")]
    assert kept == ["for ann", "for bob", ""]


def test_whoever_has_signed_in_by_themselves_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """make up invites everybody to do so, and a new password would shut them out again."""
    lab = Lab()
    monkeypatch.setattr(lab, "table", lambda question: [["ann", "f"], ["bob", "t"], ["cid", "t"]])
    memory = Memory(tmp_path / "day.json")
    memory.put("cid", "password", "known from the day")
    load = Load(lab, Story(lab.company.about.timezone), memory, 3)
    monkeypatch.setattr(load.door, "first_password", lambda login: f"for {login}")
    monkeypatch.setattr("tests.load.scenes._signs_in", lambda who: Look("sign-in", 0.1))
    load.everybody_signs_in()
    load.close()
    lab.http.close()
    assert [who.login for who in load.people] == ["ann", "cid"]
    assert not memory.get("bob", "password"), "nobody has ordered a new one"
    assert "без тих, хто вже ввійшов сам: bob" in capsys.readouterr().out
    assert not load.broken


def test_unfinished_requests_hold_their_places_until_the_scene_is_over() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(5)
        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        with unfinished(address, len(UNFINISHED) + 1):
            held = [server.accept()[0] for _ in range(len(UNFINISHED) + 1)]
            for line in held:
                line.settimeout(5)
            assert [line.recv(1000) for line in held[1:3]] == list(UNFINISHED[1:])
            for line in held:
                line.setblocking(False)
                with pytest.raises(BlockingIOError):  # still there, and has nothing to add
                    line.recv(1)
        for line in held:
            line.settimeout(5)
            assert line.recv(1) == b"", "gone"
            line.close()
