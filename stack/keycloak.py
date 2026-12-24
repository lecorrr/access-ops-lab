#!/usr/bin/env python3
"""What only the emergency administrator of Keycloak may do, because the desk has no such rights.

    uv run stack/keycloak.py new-secret                 for the client of the desk itself
    uv run stack/keycloak.py lost-phone roman.bondar    the next sign-in sets up another one
    uv run stack/keycloak.py unlock roman.bondar        after too many wrong passwords

Whoever takes away a second factor could come in as that person. So it takes two: one has seen the
person, the other one types. Keycloak keeps a log of what its administrators do.
"""

import argparse
import sys
from datetime import UTC, datetime
from typing import Any

from bootstrap import KEYCLOAK, OPENBAO, REALM, Realm, client, read_env, store, stored

from accessops.connectors.openbao import BaoSecrets, OpenBao

USERS = f"/admin/realms/{REALM}/users"


def new_secret(realm: Realm, env: dict[str, str]) -> str:
    """Keycloak first and OpenBao second: between them the desk waits, and tries again."""
    kept = BaoSecrets(OpenBao(OPENBAO, env["OPENBAO_ROLE_ID"], env["OPENBAO_SECRET_ID"]))
    path = "ops/services/keycloak"
    before = stored(kept, path)
    where = f"/admin/realms/{REALM}/clients/{realm.client_id('access-ops')}/client-secret"
    store(
        kept,
        path,
        {"client_id": "access-ops", "current": realm.call("POST", where).json()["value"]},
    )
    if not lets_in(stored(kept, path)):
        raise SystemExit("Keycloak refuses the secret that it has just issued")
    if lets_in(before):
        raise SystemExit("Keycloak still takes the old secret")
    return "the new secret works, and the old one does not"


def lets_in(secret: str) -> bool:
    answer = client(KEYCLOAK).post(
        f"/realms/{REALM}/protocol/openid-connect/token",
        data={"grant_type": "client_credentials"},
        auth=("access-ops", secret),
    )
    return answer.is_success


def lost_phone(realm: Realm, login: str) -> str:
    person = find(realm, login)
    account = f"{USERS}/{person['id']}"
    kept = realm.call("GET", f"{account}/credentials").json()
    factors = [one["id"] for one in kept if one["type"] == "otp"]
    if not factors:
        raise SystemExit(f"{login} has no second factor")
    # First the demand for another one: between the two steps nobody is left with a password alone.
    actions = sorted({*person.get("requiredActions", []), "CONFIGURE_TOTP"})
    realm.call("PUT", account, json={"requiredActions": actions})
    for factor in factors:
        realm.call("DELETE", f"{account}/credentials/{factor}")
    realm.call("POST", f"{account}/logout")  # the lost phone may be signed in somewhere
    return f"{login} is signed out everywhere, and the next sign-in asks to set up another phone"


def unlock(realm: Realm, login: str) -> str:
    where = f"/admin/realms/{REALM}/attack-detection/brute-force/users/{find(realm, login)['id']}"
    lock = realm.call("GET", where).json()
    if not lock["disabled"]:
        raise SystemExit(f"{login} is not locked; wrong passwords lately: {lock['numFailures']}")
    realm.call("DELETE", where)
    last = datetime.fromtimestamp(lock["lastFailure"] / 1000, UTC)
    return (
        f"{login} may try again; there were {lock['numFailures']} wrong passwords, "
        f"the last at {last:%H:%M:%S} UTC from {lock['lastIPFailure']}"
    )


def find(realm: Realm, login: str) -> dict[str, Any]:
    params = {"username": login, "exact": "true"}
    found: list[dict[str, Any]] = realm.call("GET", USERS, params=params).json()
    if not found:
        raise SystemExit(f"{login} has no account in Keycloak")
    return found[0]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    what = parser.add_subparsers(dest="what", required=True)
    what.add_parser("new-secret")
    what.add_parser("lost-phone").add_argument("login")
    what.add_parser("unlock").add_argument("login")
    chosen = parser.parse_args()
    env = read_env()
    realm = Realm(env["KEYCLOAK_ADMIN_PASSWORD"])
    match chosen.what:
        case "new-secret":
            said = new_secret(realm, env)
        case "lost-phone":
            said = lost_phone(realm, chosen.login)
        case _:
            said = unlock(realm, chosen.login)
    print(f"Keycloak: {said}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
