"""How the people of the lab get in, also when somebody has signed in as one of them before."""

from pathlib import Path
from urllib.parse import parse_qsl

import httpx
import pytest

from tests.browser import one_time_code
from tests.day.lab import Lab
from tests.day.people import SECOND_FACTOR, Colleague, Door, Memory, OtherPhone
from tests.day.story import Story

LOGIN, PASSWORD, PHONE = "ann.one", "what Ann has chosen", "the phone of Ann"
ASKS = {
    "password": '<form action="/password"><input name="username"><input name="password"></form>',
    "code": '<form action="/code"><input name="otp"></form>',
}


class SignIn:
    """What Keycloak asks before the desk opens: a password, then a code that opens only once."""

    def __init__(self) -> None:
        self.used: set[str] = set()
        self.codes = 0  # how many it was given

    def __call__(self, request: httpx.Request) -> httpx.Response:
        given = dict(parse_qsl(request.content.decode()))
        match request.url.path:
            case "/" if "in=yes" in request.headers["cookie"]:
                return httpx.Response(200, html="<p>Сьогодні</p>")
            case "/":
                return httpx.Response(302, headers={"location": "http://keycloak.test/password"})
            case "/password":
                asks = "code" if given.get("password") == PASSWORD else "password"
                return httpx.Response(200, html=ASKS[asks])
            case _:
                return self._code(given["otp"])

    def _code(self, code: str) -> httpx.Response:
        self.codes += 1
        if code != one_time_code(PHONE.encode()) or code in self.used:
            return httpx.Response(200, html=ASKS["code"])
        self.used.add(code)
        address = "http://localhost:8400/"
        return httpx.Response(302, headers={"location": address, "set-cookie": "in=yes; Path=/"})


@pytest.fixture
def keycloak() -> SignIn:
    return SignIn()


@pytest.fixture
def memory(tmp_path: Path) -> Memory:
    return Memory(tmp_path / "day.json")


@pytest.fixture
def ann(keycloak: SignIn, memory: Memory) -> Colleague:
    lab = Lab()
    lab.http.close()
    http = httpx.Client(transport=httpx.MockTransport(keycloak))
    return Colleague(LOGIN, lab, Story(lab.company.about.timezone), memory, http)


@pytest.fixture(autouse=True)
def waited(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The clock of these tests goes on only while somebody waits, and this is for how long."""
    pauses: list[float] = []
    monkeypatch.setattr("time.time", lambda: 1_000_000_000.0 + sum(pauses))
    monkeypatch.setattr("time.sleep", pauses.append)
    return pauses


def test_whoever_needs_a_new_password_still_has_the_phone(ann: Colleague, memory: Memory) -> None:
    memory.put(LOGIN, "password", "the one before")
    memory.put(LOGIN, SECOND_FACTOR, PHONE)
    assert not ann.sign_in()
    assert not memory.get(LOGIN, "password"), "nobody tries it again"
    assert ann.sign_in(PASSWORD)


def test_a_code_that_was_used_a_moment_ago_waits_for_the_next_one(
    ann: Colleague, memory: Memory, keycloak: SignIn, waited: list[float]
) -> None:
    memory.put(LOGIN, SECOND_FACTOR, PHONE)
    keycloak.used.add(one_time_code(PHONE.encode()))
    assert ann.sign_in(PASSWORD)
    assert keycloak.codes == 2
    assert 0 < sum(waited) <= 30


def test_a_phone_that_is_not_theirs_any_more_ends_the_attempt(
    ann: Colleague, memory: Memory, keycloak: SignIn
) -> None:
    """Keycloak locks whoever goes on trying."""
    memory.put(LOGIN, SECOND_FACTOR, "the phone that Ann has lost")
    with pytest.raises(OtherPhone, match=r"ann\.one signs in with a phone that is not known here"):
        ann.sign_in(PASSWORD)
    assert keycloak.codes == 2


def test_whoever_set_up_their_own_phone_is_told_how_to_go_on(
    ann: Colleague, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lab invites everybody to try a sign-in, and then the day cannot be this person."""
    operator = Colleague("bob.two", ann.lab, ann.story, ann.memory, httpx.Client())
    door = Door(operator)
    monkeypatch.setattr(door, "first_password", lambda login: PASSWORD)
    with pytest.raises(SystemExit, match=r"uv run stack/keycloak\.py lost-phone ann\.one"):
        door.lets_in(ann)
