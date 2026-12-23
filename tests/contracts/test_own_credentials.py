"""The credentials that the desk replaces by itself."""

import secrets
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass

import pytest
from psycopg import sql

from accessops.connectors.gitea import GiteaPassword
from accessops.connectors.grafana import GrafanaPassword
from accessops.connectors.mattermost import MattermostToken
from accessops.connectors.postgres import PostgresPassword, Server, connect
from accessops.fakes import FakePassword, FakeTokens
from accessops.ports import NewAccount, PasswordHolder, Refused, SecretStore, TokenIssuer
from tests.contracts.conftest import lab, real
from tests.contracts.visitors import GiteaPlace, Place, good

Held = tuple[PasswordHolder, str]
Lend = Callable[[], Iterator[Held]]


@pytest.fixture(
    params=["fake", *(pytest.param(name, marks=real) for name in ("gitea", "grafana", "postgres"))]
)
def held(request: pytest.FixtureRequest, newcomer: NewAccount) -> Iterator[Held]:
    """An account of its own for each test, and its password."""
    password = f"{secrets.token_urlsafe(24)}-aA1"
    if request.param == "fake":
        yield FakePassword(password), password
    elif request.param == "postgres":
        yield from database_role(password)
    else:
        places: dict[str, Place] = request.getfixturevalue("live_places")
        yield from service_account(places[request.param], newcomer, password)


def service_account(place: Place, who: NewAccount, password: str) -> Iterator[Held]:
    external_id = place.connector.create(who, place.strong, password)
    holder: GiteaPassword | GrafanaPassword
    if isinstance(place, GiteaPlace):
        path = f"/api/v1/admin/users/{who.login}"
        good(place._desk().patch(path, json={"must_change_password": False}))
        holder = GiteaPassword(place.url, who.login)
    else:
        holder = GrafanaPassword(lab("DESK_GRAFANA_URL"), who.login)
    yield holder, password
    vars(holder)["_api"].close()
    place.remove(external_id)
    place.close()


def database_role(password: str) -> Iterator[Held]:
    """On the throwaway server, where the lab lets us be an administrator."""
    host, role = lab("DESK_SCRATCH_DB_HOST"), f"contract_{secrets.token_hex(4)}"
    admin = Server(host, 5432, "postgres")
    with closing(connect(admin, lab("DESK_SCRATCH_DB_PASSWORD"), "postgres")) as connection:
        connection.autocommit = True
        connection.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        yield PostgresPassword(Server(host, 5432, role), "postgres"), password
        connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_only_the_right_password_works(held: Held) -> None:
    holder, password = held
    assert holder.works(password)
    assert not holder.works("something else")


def test_a_changed_password_works_at_once_and_the_old_one_does_not(held: Held) -> None:
    holder, old = held
    new = f"{secrets.token_urlsafe(24)}-bB2"
    holder.change(old, new)
    assert holder.works(new)
    assert not holder.works(old)


def test_nobody_changes_it_without_the_current_one(held: Held) -> None:
    holder, password = held
    with pytest.raises(Refused):
        holder.change("a guess", "mine now, thank you-aA1")
    assert holder.works(password)


@dataclass(frozen=True, slots=True)
class Live:
    issuer: TokenIssuer
    value: str
    token_id: str


@pytest.fixture(params=["fake", pytest.param("mattermost", marks=real)])
def live(request: pytest.FixtureRequest) -> Iterator[Live]:
    """The token that is in use. The tests leave it alive: the lab goes on working with it."""
    if request.param == "fake":
        yield Live(FakeTokens("value-0"), "value-0", "token-1")
        return
    store: SecretStore = request.getfixturevalue("live_secrets")
    kept = store.read("ops/services/mattermost").values
    issuer = MattermostToken(lab("DESK_MATTERMOST_URL"))
    yield Live(issuer, kept["current"], kept["token_id"])
    vars(issuer)["_api"].close()


def test_a_new_token_works_beside_the_old_one_until_the_others_are_revoked(live: Live) -> None:
    issued = live.issuer.issue(live.value, "contract")
    assert issued.value != live.value
    assert live.issuer.works(issued.value)
    assert live.issuer.works(live.value)
    assert live.issuer.revoke_others(live.value, keep=live.token_id) >= 1
    assert not live.issuer.works(issued.value)
    assert live.issuer.works(live.value)


def test_a_wrong_token_neither_works_nor_makes_another(live: Live) -> None:
    assert not live.issuer.works("nonsense")
    with pytest.raises(Refused):
        live.issuer.issue("nonsense", "contract")
