"""What only the sign-in service has: groups that stand for roles, and a second factor."""

import pytest

from accessops.ports import NewAccount, OutsideError, SecretStore
from tests.contracts.conftest import real
from tests.contracts.visitors import KeycloakPlace, Place

pytestmark = real


@pytest.fixture
def keycloak(live_places: dict[str, Place]) -> KeycloakPlace:
    place = live_places["keycloak"]
    assert isinstance(place, KeycloakPlace)
    return place


def test_an_operator_sets_up_a_second_factor_before_getting_in(
    keycloak: KeycloakPlace, newcomer: NewAccount
) -> None:
    external_id = keycloak.connector.create(newcomer, "operator", "a-first-password-aA1")
    try:
        assert keycloak.visit(newcomer.login, "a-first-password-aA1") is not None
        assert sorted(keycloak.asked_for) == ["password", "second factor"]
    finally:
        keycloak.remove(external_id)
        keycloak.close()


def test_whoever_becomes_an_operator_is_asked_for_a_second_factor_once(
    keycloak: KeycloakPlace, newcomer: NewAccount
) -> None:
    external_id = keycloak.connector.create(newcomer, "employee", "a-first-password-aA1")
    try:
        keycloak.connector.set_role(external_id, "operator")
        assert keycloak.visit(newcomer.login, "a-first-password-aA1") is not None
        assert "second factor" in keycloak.asked_for
        # Already set up: raising the role again asks for nothing.
        keycloak.connector.set_role(external_id, "auditor")
        account = keycloak.keycloak._call(
            keycloak.keycloak._sign_in(), "GET", f"/users/{external_id}"
        )
        assert account.json()["requiredActions"] == []
    finally:
        keycloak.remove(external_id)
        keycloak.close()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/clients"),  # with the secrets of every client in it
        ("PUT", ""),  # the realm itself
        ("POST", "/clients"),
        ("GET", "/identity-provider/instances"),
    ],
)
def test_the_desk_manages_people_and_nothing_else_in_the_realm(
    keycloak: KeycloakPlace, method: str, path: str
) -> None:
    session = keycloak.keycloak._sign_in()
    with pytest.raises(OutsideError, match="answered 403"):
        keycloak.keycloak._call(session, method, path, json={} if method != "GET" else None)


def test_a_role_without_a_group_is_a_mistake_in_the_realm(
    keycloak: KeycloakPlace, live_secrets: SecretStore
) -> None:
    from accessops.connectors.keycloak import Keycloak

    other = Keycloak(
        keycloak.url, keycloak.realm, live_secrets, "ops/services/keycloak",
        ranked=("employee", "emperor"), second_factor=set(),
    )  # fmt: skip
    try:
        with pytest.raises(OutsideError, match="the realm has no group emperor"):
            other.accounts()
    finally:
        vars(other)["_api"].close()
