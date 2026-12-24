#!/usr/bin/env python3
"""Do the emergency passwords still open the doors? An envelope in a safe proves nothing.

    uv run stack/emergency.py

Tries every account of .env that people fall back on when the desk cannot help. Changes nothing.
"""

import sys
from collections.abc import Callable

from bootstrap import (
    GITEA,
    GRAFANA,
    KEYCLOAK,
    MATTERMOST,
    client,
    database_lets_in,
    read_env,
)
from keepers import EMERGENCY, Door


def keycloak(password: str) -> bool:
    asked = {"grant_type": "password", "client_id": "admin-cli", "username": "admin"}
    path = "/realms/master/protocol/openid-connect/token"
    answer = client(KEYCLOAK).post(path, data=asked | {"password": password})
    return answer.is_success


def gitea(password: str) -> bool:
    return client(GITEA).get("/api/v1/user", auth=("root-admin", password)).is_success


def grafana(password: str) -> bool:
    return client(GRAFANA).get("/api/user", auth=("admin", password)).is_success


def mattermost(password: str) -> bool:
    chat = client(MATTERMOST)
    who = {"login_id": "root-admin", "password": password}
    answer = chat.post("/api/v4/users/login", json=who)
    if answer.is_success:
        mine = {"Authorization": f"Bearer {answer.headers['token']}"}
        chat.post("/api/v4/users/logout", headers=mine).raise_for_status()
    return answer.is_success


def openbao(password: str) -> bool:
    try:
        with Door(EMERGENCY, password):
            return True
    except SystemExit:
        return False


def postgres(password: str) -> bool:
    return database_lets_in("postgres", "postgres", password)


DOORS: dict[str, tuple[str, Callable[[str], bool]]] = {
    "Keycloak, admin": ("KEYCLOAK_ADMIN_PASSWORD", keycloak),
    "Gitea, root-admin": ("GITEA_ADMIN_PASSWORD", gitea),
    "Mattermost, root-admin": ("MATTERMOST_ADMIN_PASSWORD", mattermost),
    "Grafana, admin": ("GRAFANA_ADMIN_PASSWORD", grafana),
    "OpenBao, root-admin": ("OPENBAO_ADMIN_PASSWORD", openbao),
    "PostgreSQL, postgres": ("POSTGRES_PASSWORD", postgres),
}


def main() -> int:
    env = read_env()
    closed = 0
    for name, (variable, opens) in DOORS.items():
        works = opens(env[variable])
        closed += not works
        print(f"{name}: {'opens' if works else f'DOES NOT OPEN with {variable}'}")
    return 1 if closed else 0


if __name__ == "__main__":
    sys.exit(main())
