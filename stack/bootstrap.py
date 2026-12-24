#!/usr/bin/env python3
"""Give the desk its own accounts in the services of the lab. Safe to run again.

Only people use the emergency administrators from .env, through the scripts of this folder. The
desk works with accounts of its own, whose passwords only OpenBao has and which it replaces itself.

    uv run stack/bootstrap.py
"""

import os
import re
import secrets
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from accessops.connectors.gitea import GiteaPassword
from accessops.connectors.grafana import GrafanaPassword
from accessops.connectors.mattermost import MattermostToken
from accessops.connectors.openbao import BaoSecrets, OpenBao
from accessops.ports import NotThere

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / ".env"
KEYCLOAK = "http://localhost:8401"
GITEA = "http://localhost:8402"
MATTERMOST = "http://localhost:8403"
GRAFANA = "http://localhost:8404"
OPENBAO = "http://localhost:8407"
DESK = "http://localhost:8400"
REALM = "dzvin"
KEYCLOAK_ADMIN = "/admin/realms/master/users"  # where the emergency account lives
TEAM = "dzvin"
GROUPS = ("employee", "auditor", "operator")
# Enough to manage people and to see when they last signed in. Not clients, not the realm.
CONNECTOR_ROLES = {"manage-users", "view-users", "query-groups", "view-events"}


def read_env() -> dict[str, str]:
    lines = ENV_FILE.read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def remember(changes: dict[str, str | None]) -> None:
    """Change .env, or take out what is None now. The file is replaced in one step."""
    lines = ENV_FILE.read_text().splitlines()
    kept = [line for line in lines if line.split("=", 1)[0] not in changes]
    kept += [f"{name}={value}" for name, value in changes.items() if value is not None]
    fresh = ENV_FILE.with_name(".env.new")
    fresh.unlink(missing_ok=True)
    descriptor = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as env:
        env.write("\n".join(kept) + "\n")
    fresh.replace(ENV_FILE)


def compose(*arguments: str, text: str = "") -> str:
    done = subprocess.run(
        ["docker", "compose", *arguments], cwd=ROOT, input=text, capture_output=True, text=True,
        check=False,
    )  # fmt: skip
    if done.returncode:
        raise RuntimeError(f"docker compose {arguments[0]} {arguments[2]}: {done.stderr.strip()}")
    return done.stdout


def client(url: str, **options: Any) -> httpx.Client:
    # trust_env: these calls carry passwords and must not go through a proxy.
    return httpx.Client(base_url=url, timeout=30, trust_env=False, **options)


def good(answer: httpx.Response, *also: int) -> httpx.Response:
    if not answer.is_success and answer.status_code not in also:
        call = f"{answer.request.method} {answer.request.url.path}"
        raise RuntimeError(f"{call} answered {answer.status_code}: {answer.text[:300]}")
    return answer


def store(kept: BaoSecrets, path: str, values: dict[str, str]) -> None:
    try:
        version = kept.read(path).version
    except NotThere:
        version = 0
    kept.write(path, values, replaces=version)


def stored(kept: BaoSecrets, path: str) -> str:
    try:
        return kept.read(path).values["current"]
    except NotThere:
        return ""


# --- Keycloak


class Realm:
    """The administrator's session lasts a minute, so every call takes a fresh one."""

    def __init__(self, password: str) -> None:
        self._http = client(KEYCLOAK)
        self._password = password

    def call(self, method: str, path: str, *also: int, **options: Any) -> httpx.Response:
        answer = good(
            self._http.post(
                "/realms/master/protocol/openid-connect/token",
                data={
                    "grant_type": "password", "client_id": "admin-cli", "username": "admin",
                    "password": self._password,
                },
            )
        )  # fmt: skip
        headers = {"Authorization": f"Bearer {answer.json()['access_token']}"}
        return good(self._http.request(method, path, headers=headers, **options), *also)

    def client_id(self, name: str) -> str:
        found = self.call("GET", f"/admin/realms/{REALM}/clients", params={"clientId": name})
        return str(found.json()[0]["id"])


def keycloak(env: dict[str, str], kept: BaoSecrets) -> None:
    realm = Realm(env["KEYCLOAK_ADMIN_PASSWORD"])
    settings = {
        "realm": REALM,
        "displayName": "Дзвін",
        "enabled": True,
        "internationalizationEnabled": True,
        "supportedLocales": ["uk", "en"],
        "defaultLocale": "uk",
        "bruteForceProtected": True,
        # Length is what counts; rules about digits and signs only make people write it down.
        "passwordPolicy": "length(15) and notUsername and notEmail",
        "ssoSessionIdleTimeout": 7200,
        "ssoSessionMaxLifespan": 36000,
        # Where "last signed in" comes from.
        "eventsEnabled": True,
        "eventsExpiration": 90 * 24 * 3600,
        "enabledEventTypes": ["LOGIN", "LOGIN_ERROR", "LOGOUT", "UPDATE_PASSWORD", "UPDATE_TOTP"],
        "adminEventsEnabled": True,
    }
    realm.call("POST", "/admin/realms", 409, json=settings)
    realm.call("PUT", f"/admin/realms/{REALM}", json=settings)
    for group in GROUPS:
        realm.call("POST", f"/admin/realms/{REALM}/groups", 409, json={"name": group})
    # An operator is made to set up a second factor and must not be able to take it away again.
    actions = f"/admin/realms/{REALM}/authentication/required-actions"
    removal = realm.call("GET", f"{actions}/delete_credential").json()
    realm.call("PUT", f"{actions}/delete_credential", json=removal | {"enabled": False})
    sign_in_client(realm, env["DESK_OIDC_CLIENT_SECRET"])
    _connector_client(realm, kept)


def sign_in_client(realm: Realm, secret: str) -> None:
    """How people sign in to the desk."""
    body = {
        "clientId": "desk",
        "name": "Служба доступів",
        "secret": secret,
        "publicClient": False,
        "standardFlowEnabled": True,
        "directAccessGrantsEnabled": False,
        "fullScopeAllowed": False,
        "redirectUris": [f"{DESK}/oidc/callback/"],
        "webOrigins": [],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": f"{DESK}/signed-out/",
        },
        "protocolMappers": [
            {
                "name": "groups",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-group-membership-mapper",
                "config": {
                    "claim.name": "groups", "full.path": "false", "id.token.claim": "true",
                    "access.token.claim": "false", "userinfo.token.claim": "true",
                },
            }
        ],
    }  # fmt: skip
    created = realm.call("POST", f"/admin/realms/{REALM}/clients", 409, json=body)
    if created.status_code == 409:
        realm.call("PUT", f"/admin/realms/{REALM}/clients/{realm.client_id('desk')}", json=body)


def _connector_client(realm: Realm, kept: BaoSecrets) -> None:
    """How the runner manages people."""
    path = "ops/services/keycloak"
    secret = stored(kept, path) or secrets.token_urlsafe(32)
    body = {
        "clientId": "access-ops",
        "name": "Ведення користувачів",
        "secret": secret,
        "publicClient": False,
        "serviceAccountsEnabled": True,
        "standardFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "fullScopeAllowed": False,
    }
    base = f"/admin/realms/{REALM}"
    if realm.call("POST", f"{base}/clients", 409, json=body).status_code == 409:
        realm.call("PUT", f"{base}/clients/{realm.client_id('access-ops')}", json=body)
    mine, management = realm.client_id("access-ops"), realm.client_id("realm-management")
    robot = realm.call("GET", f"{base}/clients/{mine}/service-account-user").json()["id"]
    every = realm.call("GET", f"{base}/clients/{management}/roles").json()
    roles = [role for role in every if role["name"] in CONNECTOR_ROLES]
    realm.call("POST", f"{base}/users/{robot}/role-mappings/clients/{management}", json=roles)
    realm.call("POST", f"{base}/clients/{mine}/scope-mappings/clients/{management}", json=roles)
    scopes = realm.call("GET", f"{base}/client-scopes").json()
    admin_api = next(one["id"] for one in scopes if one["name"] == "kc-admin-api")
    realm.call("PUT", f"{base}/clients/{mine}/optional-client-scopes/{admin_api}")
    store(kept, path, {"client_id": "access-ops", "current": secret})


def gitea(env: dict[str, str], kept: BaoSecrets) -> None:
    emergency = ("root-admin", env["GITEA_ADMIN_PASSWORD"])
    http = client(GITEA, auth=emergency)
    if http.get("/api/v1/user").status_code == 401:
        # There is no API for the very first account.
        compose(
            "exec", "-T", "gitea", "gitea", "admin", "user", "create", "--admin",
            "--username", emergency[0], "--password", emergency[1],
            "--email", "root-admin@dzvin.example", "--must-change-password=false",
        )  # fmt: skip
    path = "ops/services/gitea"
    if GiteaPassword(GITEA, "desk").works(stored(kept, path) or "none"):
        return
    password = secrets.token_urlsafe(32)
    body = {
        "username": "desk", "email": "desk@dzvin.example", "password": password,
        "must_change_password": False,
    }  # fmt: skip
    good(http.post("/api/v1/admin/users", json=body), 409, 422)  # it is there: 422 before 28.0
    changes = {"admin": True, "password": password, "must_change_password": False}
    good(http.patch("/api/v1/admin/users/desk", json=changes))
    store(kept, path, {"login": "desk", "current": password})


def grafana(env: dict[str, str], kept: BaoSecrets) -> None:
    path = "ops/services/grafana"
    if GrafanaPassword(GRAFANA, "desk").works(stored(kept, path) or "none"):
        return
    http = client(GRAFANA, auth=("admin", env["GRAFANA_ADMIN_PASSWORD"]))
    password = secrets.token_urlsafe(32)
    body = {"login": "desk", "email": "desk@dzvin.example", "name": "Desk", "password": password}
    created = good(http.post("/api/admin/users", json=body), 412)
    user_id = good(http.get("/api/users/lookup", params={"loginOrEmail": "desk"})).json()["id"]
    if created.status_code == 412:
        # Only for an account from an earlier run: Grafana refuses the password it already has.
        good(http.put(f"/api/admin/users/{user_id}/password", json={"password": password}))
    good(http.put(f"/api/admin/users/{user_id}/permissions", json={"isGrafanaAdmin": True}))
    good(http.patch(f"/api/org/users/{user_id}", json={"role": "Admin"}))
    store(kept, path, {"login": "desk", "current": password})


def mattermost(env: dict[str, str], kept: BaoSecrets) -> None:
    path = "ops/services/mattermost"
    if MattermostToken(MATTERMOST).works(stored(kept, path) or "none"):
        return
    name, password = "root-admin", env["MATTERMOST_ADMIN_PASSWORD"]
    http = client(f"{MATTERMOST}/api/v4")
    login = {"login_id": name, "password": password}
    answer = http.post("/users/login", json=login)
    if answer.status_code == 401:
        # The first account of a new server becomes its administrator.
        first = {"username": name, "email": "root-admin@dzvin.example", "password": password}
        good(http.post("/users", json=first))
        answer = http.post("/users/login", json=login)
    http.headers["Authorization"] = f"Bearer {good(answer).headers['token']}"
    team = {"name": TEAM, "display_name": "Дзвін", "type": "I"}
    good(http.post("/teams", json=team), 400)
    team_id = good(http.get(f"/teams/name/{TEAM}")).json()["id"]
    channel = {
        "team_id": team_id, "name": "it-desk", "display_name": "Служба доступів", "type": "P",
    }  # fmt: skip
    good(http.post("/channels", json=channel), 400)
    channel_id = good(http.get(f"/teams/{team_id}/channels/name/it-desk")).json()["id"]
    bot = {"username": "desk", "display_name": "Служба доступів", "description": "Бот служби"}
    good(http.post("/bots", json=bot), 400)
    bot_id = good(http.get("/users/username/desk")).json()["id"]
    good(http.put(f"/users/{bot_id}/roles", json={"roles": "system_user system_admin"}))
    good(http.post(f"/teams/{team_id}/members", json={"team_id": team_id, "user_id": bot_id}))
    good(http.post(f"/channels/{channel_id}/members", json={"user_id": bot_id}))
    issued = good(http.post(f"/users/{bot_id}/tokens", json={"description": "bootstrap"})).json()
    store(kept, path, {"current": issued["token"], "token_id": issued["id"]})
    good(http.post("/users/logout"))


def alert_hook(env: dict[str, str], kept: BaoSecrets) -> None:
    """A way into the channel for the monitoring alone, for when the desk is what broke."""
    http, team_id = _chat_of_the_desk(kept)
    hook = next(iter(_alert_hooks(http, team_id)), None)
    if hook is None:
        channel = good(http.get(f"/teams/{team_id}/channels/name/it-desk")).json()
        body = {
            "channel_id": channel["id"], "channel_locked": True, "display_name": "Alertmanager",
            "description": "Сповіщення про саму службу доступів",
        }  # fmt: skip
        hook = good(http.post("/hooks/incoming", json=body)).json()
    address = f"http://mattermost:8065/hooks/{hook['id']}"
    if env.get("CHAT_ALERT_HOOK") != address:
        remember({"CHAT_ALERT_HOOK": address})


def forget_alert_hook(kept: BaoSecrets) -> None:
    http, team_id = _chat_of_the_desk(kept)
    for hook in _alert_hooks(http, team_id):
        good(http.delete(f"/hooks/incoming/{hook['id']}"))


def _chat_of_the_desk(kept: BaoSecrets) -> tuple[httpx.Client, str]:
    token = stored(kept, "ops/services/mattermost")
    http = client(f"{MATTERMOST}/api/v4", headers={"Authorization": f"Bearer {token}"})
    return http, good(http.get(f"/teams/name/{TEAM}")).json()["id"]


def _alert_hooks(http: httpx.Client, team_id: str) -> list[dict[str, Any]]:
    hooks = good(http.get("/hooks/incoming", params={"team_id": team_id, "per_page": 200})).json()
    return [one for one in hooks if one["display_name"] == "Alertmanager"]


def backup_role(env: dict[str, str], kept: BaoSecrets) -> None:
    path = "ops/databases/backup"
    kept_now = stored(kept, path)
    if kept_now and database_lets_in("backup", "gitea", kept_now):
        return
    password = secrets.token_urlsafe(32)
    set_database_password("backup", password)
    store(kept, path, {"current": password})


def set_database_password(role: str, password: str) -> None:
    """Letters, digits, - and _ are all that our passwords have, so they are safe in quotes."""
    if not re.fullmatch(r"[\w-]+", password, re.ASCII):
        raise ValueError("this password would not be safe inside a statement")
    statement = f"ALTER ROLE {role} PASSWORD '{password}';\n"
    compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-q",
            text=statement)  # fmt: skip


def database_lets_in(role: str, database: str, password: str) -> bool:
    """Asked over the network, as the services do: on 127.0.0.1 any password is good enough."""
    ask = f"psql --host postgres --username {role} --dbname {database} --command 'SELECT 1'"
    try:
        compose("exec", "-T", "postgres", "sh", text=f"PGPASSWORD='{password}' {ask}")
    except RuntimeError as error:
        if "password authentication failed" in str(error):
            return False
        raise
    return True


STEPS: dict[str, Callable[[dict[str, str], BaoSecrets], None]] = {
    "Keycloak": keycloak,
    "Gitea": gitea,
    "Grafana": grafana,
    "Mattermost": mattermost,
    "Alertmanager": alert_hook,
    "PostgreSQL": backup_role,
}


def main() -> int:
    env = read_env()
    kept = BaoSecrets(OpenBao(OPENBAO, env["OPENBAO_ROLE_ID"], env["OPENBAO_SECRET_ID"]))
    for name, step in STEPS.items():
        step(env, kept)
        print(f"{name}: ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
