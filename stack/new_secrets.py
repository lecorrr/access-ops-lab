#!/usr/bin/env python3
"""Change the passwords of .env: whoever could read that file on the server knew them all.

    uv run stack/new_secrets.py --list                what is in there, and how each one changes
    uv run stack/new_secrets.py DB_GITEA_PASSWORD     this one; several names are fine too
    uv run stack/new_secrets.py --all                 everything that this script can change

A new value is written down before a service learns it, so what a broken run has begun the next one
finishes. Containers that use a changed value restart once, at the end.
"""

import argparse
import secrets
import sys
from collections.abc import Callable, Iterable, Mapping
from functools import partial

import networks
from bootstrap import (
    GITEA,
    GRAFANA,
    KEYCLOAK_ADMIN,
    MATTERMOST,
    OPENBAO,
    Realm,
    alert_hook,
    client,
    compose,
    database_lets_in,
    forget_alert_hook,
    good,
    read_env,
    remember,
    set_database_password,
    sign_in_client,
)
from emergency import DOORS
from keepers import EMERGENCY, Door

from accessops.connectors.openbao import BaoSecrets, OpenBao

Env = dict[str, str]
BEGUN = "_BEGUN"  # the name in .env that a new value has until its service has taken it
HOOK = "CHAT_ALERT_HOOK"  # made up by Mattermost and not by us

# The role behind each database password, and a database that it may enter.
ROLES = {
    "POSTGRES_PASSWORD": ("postgres", "postgres"),
    "DB_KEYCLOAK_PASSWORD": ("keycloak", "keycloak"),
    "DB_GITEA_PASSWORD": ("gitea", "gitea"),
    "DB_MATTERMOST_PASSWORD": ("mattermost", "mattermost"),
    "DB_GRAFANA_PASSWORD": ("grafana", "grafana"),
    "DB_OWNER_PASSWORD": ("accessops_owner", "accessops"),
    "DB_APP_PASSWORD": ("accessops_app", "accessops"),
}


def keycloak_admin(env: Env, fresh: str) -> None:
    realm = Realm(env["KEYCLOAK_ADMIN_PASSWORD"])
    found = realm.call("GET", KEYCLOAK_ADMIN, params={"username": "admin", "exact": "true"})
    account = f"{KEYCLOAK_ADMIN}/{found.json()[0]['id']}"
    body = {"type": "password", "value": fresh, "temporary": False}
    realm.call("PUT", f"{account}/reset-password", json=body)


def gitea_admin(env: Env, fresh: str) -> None:
    http = client(GITEA, auth=("root-admin", env["GITEA_ADMIN_PASSWORD"]))
    body = {"password": fresh, "must_change_password": False}
    good(http.patch("/api/v1/admin/users/root-admin", json=body))


def mattermost_admin(env: Env, fresh: str) -> None:
    chat, old = client(f"{MATTERMOST}/api/v4"), env["MATTERMOST_ADMIN_PASSWORD"]
    me = good(chat.post("/users/login", json={"login_id": "root-admin", "password": old}))
    chat.headers["Authorization"] = f"Bearer {me.headers['token']}"
    body = {"current_password": old, "new_password": fresh}
    good(chat.put(f"/users/{me.json()['id']}/password", json=body))


def grafana_admin(env: Env, fresh: str) -> None:
    old = env["GRAFANA_ADMIN_PASSWORD"]
    http = client(GRAFANA, auth=("admin", old))
    good(http.put("/api/user/password", json={"oldPassword": old, "newPassword": fresh}))


def openbao_admin(env: Env, fresh: str) -> None:
    with Door(EMERGENCY, env["OPENBAO_ADMIN_PASSWORD"]) as door:
        door.call("POST", f"/auth/userpass/users/{EMERGENCY}/password", password=fresh)


def desk_client(env: Env, fresh: str) -> None:
    sign_in_client(Realm(env["KEYCLOAK_ADMIN_PASSWORD"]), fresh)


def database_role(role: str, env: Env, fresh: str) -> None:
    set_database_password(role, fresh)


def nobody(env: Env, fresh: str) -> None:
    """The containers on both sides read this one when they start."""


# In this order: the accounts first, while everything still runs, and the databases last.
CHANGES: Mapping[str, tuple[str, Callable[[Env, str], None]]] = {
    "GITEA_ADMIN_PASSWORD": ("the emergency account of Gitea", gitea_admin),
    "MATTERMOST_ADMIN_PASSWORD": ("the emergency account of Mattermost", mattermost_admin),
    "GRAFANA_ADMIN_PASSWORD": ("the emergency account of Grafana", grafana_admin),
    "OPENBAO_ADMIN_PASSWORD": ("the door to OpenBao for people", openbao_admin),
    "DESK_OIDC_CLIENT_SECRET": ("how the desk asks Keycloak who somebody is", desk_client),
    "KEYCLOAK_ADMIN_PASSWORD": ("the emergency account of Keycloak", keycloak_admin),
    "DESK_SECRET_KEY": ("the sessions of the desk: everybody signs in again", nobody),
    "DESK_ALERT_TOKEN": ("how Alertmanager reports to the desk", nobody),
    "REST_SERVER_PASSWORD": ("adding to the backup server", nobody),
    "SCRATCH_DB_PASSWORD": ("the database where restores are tried", nobody),
} | {
    name: (f"the database role {role}", partial(database_role, role))
    for name, (role, _) in ROLES.items()
}
# Where a value can be tried without waiting for a container.
LETS_IN: dict[str, Callable[[str], bool]] = {
    name: partial(database_lets_in, role, database) for name, (role, database) in ROLES.items()
} | {variable: opens for variable, opens in DOORS.values()}
BY_HAND = {
    "RESTIC_PASSWORD": "the key of the copies, docs/uk/runbooks/backups.md",
    "OPENBAO_SEAL_KEY": "with everything in OpenBao, docs/uk/runbooks/rotation.md",
    "OPENBAO_ROLE_ID": "with everything in OpenBao",
    "OPENBAO_SECRET_ID": "with everything in OpenBao",
    "OPENBAO_WEB_ROLE_ID": "with everything in OpenBao",
    "OPENBAO_WEB_SECRET_ID": "with everything in OpenBao",
    "GITEA_SECRET_KEY": "never: Gitea could not read the second factors that it keeps",
}


def change(name: str) -> None:
    env = read_env()
    begun = env.get(name + BEGUN, "")
    fresh = begun or secrets.token_urlsafe(40)
    remember({name + BEGUN: fresh})
    # Asked only after a broken run: a wrong password too many locks some of these accounts.
    if not (begun and name in LETS_IN and LETS_IN[name](fresh)):
        CHANGES[name][1](env, fresh)
    remember({name: fresh, name + BEGUN: None})


def change_hook() -> None:
    env = read_env()
    kept = BaoSecrets(OpenBao(OPENBAO, env["OPENBAO_ROLE_ID"], env["OPENBAO_SECRET_ID"]))
    forget_alert_hook(kept)
    alert_hook(env, kept)


def change_all(names: Iterable[str]) -> int:
    """How many old values still open something."""
    before = read_env()
    chosen = [name for name in (HOOK, *CHANGES) if name in names]
    for name in chosen:
        if name == HOOK:
            change_hook()
        else:
            change(name)
        print(f"{name}: changed")
    print("restarting what uses them")
    compose("up", "--detach", "--wait")
    still = [name for name in chosen if name in LETS_IN and LETS_IN[name](before[name])]
    for name in still:
        print(f"{name}: THE OLD ONE STILL WORKS")
    if not still:
        print("every old value that can be tried is refused")
    return len(still)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--list", action="store_true")
    what.add_argument("--all", action="store_true")
    what.add_argument("names", nargs="*", default=[], metavar="NAME")
    chosen = parser.parse_args()
    if chosen.list:
        for name, (about, _) in CHANGES.items():
            print(f"{name:27}{about}")
        print(f"{HOOK:27}how Alertmanager writes to the chat by itself")
        for name, how in BY_HAND.items():
            print(f"{name:27}not here: {how}")
        return 0
    names = {*CHANGES, HOOK} if chosen.all else set(chosen.names)
    for name in sorted(names - {*CHANGES, HOOK}):
        parser.error(f"{name}: {BY_HAND.get(name, 'there is no such value in .env')}")
    if networks.main([]):
        return 1
    return 1 if change_all(names) else 0


if __name__ == "__main__":
    sys.exit(main())
