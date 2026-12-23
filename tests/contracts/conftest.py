"""Each fixture hands out the fake, and in the lab also the real thing."""

import os
import secrets
from collections.abc import Iterator

import pytest

from accessops.connectors.openbao import BaoSecrets, OpenBao
from accessops.fakes import FakeSecrets
from accessops.ports import NewAccount, SecretStore
from tests.contracts.visitors import REAL, FakePlace, Place

real = pytest.mark.stack


def lab(name: str) -> str:
    """A setting of the lab. Its absence is a mistake in how the tests were started."""
    value = os.environ.get(name)
    if not value:
        pytest.fail(f"{name} is not set: run these tests with make test-stack")
    return value


@pytest.fixture(scope="session")
def bao() -> Iterator[OpenBao]:
    """OpenBao with the runner's key."""
    opened = OpenBao(
        lab("DESK_OPENBAO_URL"), lab("DESK_OPENBAO_ROLE_ID"), lab("DESK_OPENBAO_SECRET_ID")
    )
    yield opened
    opened.api.close()


@pytest.fixture(scope="session")
def live_secrets(bao: OpenBao) -> SecretStore:
    return BaoSecrets(bao)


@pytest.fixture(params=["fake", pytest.param("real", marks=real)])
def secret_store(request: pytest.FixtureRequest) -> SecretStore:
    if request.param == "fake":
        return FakeSecrets()
    store: SecretStore = request.getfixturevalue("live_secrets")
    return store


@pytest.fixture(scope="session")
def live_places(live_secrets: SecretStore) -> Iterator[dict[str, Place]]:
    places = {name: build(live_secrets) for name, build in REAL.items()}
    yield places
    for place in places.values():
        # A connector keeps its connection as long as the process lives, and the tests end sooner.
        vars(place.connector)["_api"].close()


@pytest.fixture(params=["fake", *(pytest.param(name, marks=real) for name in REAL)])
def place(request: pytest.FixtureRequest) -> Iterator[Place]:
    fake = request.param == "fake"
    chosen = FakePlace() if fake else request.getfixturevalue("live_places")[request.param]
    yield chosen
    chosen.close()


@pytest.fixture
def newcomer() -> NewAccount:
    login = f"contract.{secrets.token_hex(4)}"
    return NewAccount(login, f"{login}@dzvin.example", "Проба", "Контрактна")


@pytest.fixture
def created(place: Place, newcomer: NewAccount) -> Iterator[tuple[str, str]]:
    """An account with the weakest role: its id and its first password."""
    password = f"{secrets.token_urlsafe(18)}-aA1"
    external_id = place.connector.create(newcomer, place.weak, password)
    yield external_id, password
    place.remove(external_id)
