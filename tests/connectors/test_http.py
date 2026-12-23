"""How a service's bad day looks from the desk."""

from collections.abc import Iterator
from contextlib import closing

import httpx
import pytest
from pydantic import BaseModel

from accessops.connectors.http import Api
from accessops.connectors.openbao import BaoSecrets, OpenBao
from accessops.ports import (
    AlreadyThere,
    NotThere,
    OutsideError,
    Refused,
    Secret,
    Unavailable,
)
from tests.connectors.server import Answer, Site, site


class Person(BaseModel):
    login: str


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, OutsideError), (401, Refused), (403, Refused), (404, NotThere), (409, AlreadyThere),
        (422, OutsideError), (429, Unavailable), (500, Unavailable), (503, Unavailable),
        # Our own services have no reason to send us elsewhere.
        (302, OutsideError),
    ],
)  # fmt: skip
def test_a_status_becomes_an_error_that_says_what_to_do_about_it(
    status: int, kind: type[OutsideError]
) -> None:
    secret = "the body names a secret"
    with site(GET_people=Answer(status, secret)) as here, closing(Api("hr", here.url)) as api:
        with pytest.raises(OutsideError, match=f"^hr: GET /people answered {status}$") as caught:
            api.call("GET", "/people")
        assert type(caught.value) is kind


def test_the_caller_can_judge_a_status_itself() -> None:
    with site(GET_people=Answer(422)) as here, closing(Api("hr", here.url)) as api:
        assert api.call("GET", "/people", also={422}).status_code == 422


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ('[{"login": 7, "password": "hunter2"}]', "hr: GET /people: 0.login: .*string"),
        ('{"login": "hunter2"}', "hr: GET /people: the answer: .*array"),
        ("<html>hunter2</html>", "hr: GET /people: the answer: Invalid JSON"),
    ],
)
def test_an_answer_of_another_shape_is_named_and_not_quoted(body: str, problem: str) -> None:
    with (
        site(GET_people=Answer(body=body)) as here,
        closing(Api("hr", here.url)) as api,
        pytest.raises(OutsideError, match=problem) as caught,
    ):
        api.read(list[Person], "/people")
    assert "hunter2" not in str(caught.value)


def test_nobody_answers() -> None:
    with site() as gone:
        pass
    with (
        closing(Api("hr", gone.url)) as api,
        pytest.raises(Unavailable, match="hr: GET /people: ConnectError"),
    ):
        api.call("GET", "/people")


def test_an_answer_that_does_not_come_is_not_waited_for_forever() -> None:
    with (
        site(GET_people=Answer(after_seconds=0.3)) as here,
        closing(Api("hr", here.url)) as api,
        pytest.raises(Unavailable, match="hr: GET /people: ReadTimeout"),
    ):
        api.call("GET", "/people", timeout=httpx.Timeout(0.1))


def test_calls_to_our_own_services_never_go_through_a_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with site(GET_people=Answer()) as here, site() as proxy:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("no_proxy", "")
        with closing(Api("hr", here.url)) as api:
            assert api.call("GET", "/people").status_code == 200
        assert proxy.asked == []


# --- the desk's session in OpenBao

LOGIN = Answer(body='{"auth": {"client_token": "t1", "lease_duration": 1200}}')
LOGIN_AGAIN = Answer(body='{"auth": {"client_token": "t2", "lease_duration": 1200}}')
STORED = Answer(body='{"data": {"data": {"current": "x"}, "metadata": {"version": 3}}}')


@pytest.fixture
def bao_site() -> Iterator[Site]:
    with site(
        POST_v1_auth_approle_login=[LOGIN, LOGIN_AGAIN], GET_v1_ops_data_services_code=STORED
    ) as here:
        yield here


def tokens(here: Site) -> list[str]:
    return [headers.get("X-Vault-Token", "") for headers in here.headers]


def test_one_session_serves_many_calls(bao_site: Site) -> None:
    bao = OpenBao(bao_site.url, "role", "secret")
    with closing(bao.api):
        store = BaoSecrets(bao)
        assert store.read("ops/services/code") == Secret({"current": "x"}, 3)
        store.read("ops/services/code")
    assert tokens(bao_site) == ["", "t1", "t1"]


def test_a_session_that_ended_early_is_taken_anew(bao_site: Site) -> None:
    bao_site.answers["GET /v1/ops/data/services/code"] = [Answer(403), STORED]
    bao = OpenBao(bao_site.url, "role", "secret")
    with closing(bao.api):
        assert BaoSecrets(bao).read("ops/services/code").version == 3
    assert tokens(bao_site) == ["", "t1", "", "t2"]


def test_a_refusal_with_a_fresh_session_is_final(bao_site: Site) -> None:
    bao_site.answers["GET /v1/ops/data/services/code"] = [Answer(403)]
    bao = OpenBao(bao_site.url, "role", "secret")
    with closing(bao.api), pytest.raises(Refused):
        BaoSecrets(bao).read("ops/services/code")
    assert len(bao_site.asked) == 4


def test_a_short_session_is_renewed_before_it_ends(bao_site: Site) -> None:
    short = Answer(body='{"auth": {"client_token": "t0", "lease_duration": 0}}')
    bao_site.answers["POST /v1/auth/approle/login"] = [short, LOGIN_AGAIN]
    bao = OpenBao(bao_site.url, "role", "secret")
    with closing(bao.api):
        BaoSecrets(bao).read("ops/services/code")
        BaoSecrets(bao).read("ops/services/code")
    assert tokens(bao_site) == ["", "t0", "", "t2"]
