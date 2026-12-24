"""How Mattermost says that it takes nobody else.

The Team Edition has a limit of 250 active accounts, and filling it for a test takes minutes. These
are the answers that version 12.2.1 gave when the lab had grown to 2,000 people.
"""

import json
from collections.abc import Callable

import pytest

from accessops.connectors.mattermost import Mattermost
from accessops.fakes import FakeSecrets
from accessops.ports import AlreadyThere, Full, NewAccount, OutsideError, ServiceConnector
from tests.connectors.server import Answer, Site, site

SOMEBODY = NewAccount("petro.rozrobnyk", "petro.rozrobnyk@dzvin.example", "Петро", "Розробник")


def refusal(reason: str) -> Answer:
    return Answer(400, json.dumps({"id": reason, "message": "...", "status_code": 400}))


def user(deleted_at: int) -> Answer:
    known = {"id": "u1", "username": SOMEBODY.login, "roles": "system_user"}
    return Answer(body=json.dumps(known | {"delete_at": deleted_at}))


def chat_at(here: Site) -> Mattermost:
    secrets = FakeSecrets()
    secrets.write("ops/services/chat", {"current": "token"}, replaces=0)
    return Mattermost(here.url, "dzvin", secrets, "ops/services/chat")


@pytest.mark.parametrize(
    ("path", "reason", "ask"),
    [
        (
            "POST_api_v4_users",
            "api.user.create_user.user_limits.exceeded",
            lambda chat: chat.create(SOMEBODY, "member", "one-time"),
        ),
        (
            "PUT_api_v4_users_u1_active",
            "app.user.update_active.user_limit.exceeded",
            lambda chat: chat.enable("u1"),
        ),
    ],
    ids=["a new account", "an account that was closed"],
)
@pytest.mark.parametrize(
    ("said", "means"),
    [("", Full), ("app.user.save.email_exists.app_error", AlreadyThere), ("else", OutsideError)],
)
def test_every_reason_of_a_refusal_has_its_own_error(
    path: str,
    reason: str,
    ask: Callable[[ServiceConnector], object],
    said: str,
    means: type[OutsideError],
) -> None:
    answers = {"GET_api_v4_users_u1": user(deleted_at=1), path: refusal(said or reason)}
    with (
        site(**answers) as here,
        pytest.raises(OutsideError, match=said or reason) as refused,
    ):
        ask(chat_at(here))
    assert type(refused.value) is means


def test_a_full_server_is_not_asked_to_open_what_is_open() -> None:
    """It would say no. The team may still be missing, and that needs no place."""
    full = refusal("app.user.update_active.user_limit.exceeded")
    with site(
        GET_api_v4_users_u1=user(deleted_at=0),
        PUT_api_v4_users_u1_active=full,
        GET_api_v4_teams_name_dzvin=Answer(body='{"id": "t1"}'),
        POST_api_v4_teams_t1_members=Answer(201),
    ) as here:
        chat_at(here).enable("u1")
    assert here.asked[-1] == "POST /api/v4/teams/t1/members"
