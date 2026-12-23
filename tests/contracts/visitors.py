"""What a person with a login and a password can do in a service, seen from the person's side."""

import hashlib
import hmac
import html
import os
import re
import secrets
import struct
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from accessops.connectors.gitea import Gitea
from accessops.connectors.grafana import Grafana
from accessops.connectors.keycloak import Keycloak
from accessops.connectors.mattermost import Mattermost
from accessops.fakes import FakeService
from accessops.ports import SecretStore, ServiceConnector


@dataclass(frozen=True, slots=True)
class Visit:
    """Somebody who has signed in."""

    goes_on: Callable[[], bool]  # does the service still know them?


class Place(ABC):
    """A service, and the ways into it."""

    weak: str
    strong: str
    unknown_id: str
    connector: ServiceConnector
    # Does a session from before the closing wake up when the account opens again?
    sessions_sleep = False

    def __init__(self) -> None:
        self._clients: list[httpx.Client] = []

    def client(self, url: str, **options: Any) -> httpx.Client:
        """A connection for one test. `trust_env`: nothing in the lab goes through a proxy."""
        opened = httpx.Client(base_url=url, trust_env=False, timeout=20, **options)
        self._clients.append(opened)
        return opened

    def close(self) -> None:
        while self._clients:
            self._clients.pop().close()

    @abstractmethod
    def visit(self, login: str, password: str) -> Visit | None:
        """Sign in, choosing a new password when told to; None when the service refuses."""

    def make_token(self, external_id: str, login: str, password: str) -> str:
        """A personal token, or "" where people have none."""
        return ""

    def token_works(self, token: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def remove(self, external_id: str) -> None:
        """Clean up behind a test, which the desk itself never does."""


class FakePlace(Place):
    weak, strong, unknown_id = "developer", "admin", "nobody"

    def __init__(self) -> None:
        super().__init__()
        self.fake = FakeService()
        self.connector = self.fake

    def visit(self, login: str, password: str) -> Visit | None:
        account = self.fake.account(login)
        if not account.active or self.fake.passwords[account.external_id] != password:
            return None
        self.fake.sign_in(account.external_id, datetime.now(UTC))
        return Visit(lambda: account.external_id in self.fake.sessions)

    def make_token(self, external_id: str, login: str, password: str) -> str:
        token = secrets.token_hex(8)
        self.fake.tokens[token] = external_id
        return token

    def token_works(self, token: str) -> bool:
        owner = self.fake.tokens.get(token)
        return any(one.external_id == owner and one.active for one in self.fake.accounts())

    def remove(self, external_id: str) -> None:
        pass


# --- the real ones


def good(answer: httpx.Response) -> httpx.Response:
    assert answer.status_code < 400, f"{answer.request.url.path}: {answer.status_code}"
    return answer


class Browser:
    """Keeps every cookie. Real browsers send the ones marked Secure to localhost as well."""

    def __init__(self, http: httpx.Client) -> None:
        self._http = http
        self._cookies: dict[str, str] = {}

    def get(self, path: str, **options: Any) -> httpx.Response:
        return self._send("GET", path, **options)

    def post(self, path: str, **options: Any) -> httpx.Response:
        return self._send("POST", path, **options)

    def _send(self, method: str, path: str, **options: Any) -> httpx.Response:
        # Pages name the address that people use; inside the lab the service has another one.
        inside = re.sub(r"^https?://[^/]+", "", path) if "://" in path else path
        cookie = "; ".join(f"{name}={value}" for name, value in self._cookies.items())
        answer = self._http.request(method, inside, headers={"Cookie": cookie}, **options)
        self._http.cookies.clear()
        for line in answer.headers.get_list("set-cookie"):
            name, _, value = line.split(";")[0].partition("=")
            self._cookies[name] = value
        return answer


class GiteaPlace(Place):
    weak, strong, unknown_id = "developer", "admin", "nobody-here"
    # Gitea has no call that ends web sessions. They die by themselves a day after the last use.
    sessions_sleep = True

    def __init__(self, store: SecretStore) -> None:
        super().__init__()
        self.url = os.environ["DESK_GITEA_URL"]
        self.connector = Gitea(self.url, store, "ops/services/gitea")
        self._store = store

    def _desk(self) -> httpx.Client:
        secret = self._store.read("ops/services/gitea").values
        return self.client(self.url, auth=(secret["login"], secret["current"]))

    def visit(self, login: str, password: str) -> Visit | None:
        browser = Browser(self.client(self.url))
        browser.get("/user/login")
        form = {"user_name": login, "password": password}
        browser.post("/user/login", data=form)
        if not self._knows(browser):
            return None
        chosen = secrets.token_urlsafe(24)
        chosen_twice = {"password": chosen, "retype": chosen}
        good(browser.post("/user/settings/change_password", data=chosen_twice))
        return Visit(lambda: self._knows(browser))

    @staticmethod
    def _knows(browser: Browser) -> bool:
        """A closed account gets a page too, with status 200 and the words "Sign-In Prohibited"."""
        page = browser.get("/user/settings")
        told_to_change = page.headers.get("location", "").endswith("change_password")
        return told_to_change or "<title>Profile" in page.text

    def make_token(self, external_id: str, login: str, password: str) -> str:
        path = f"/api/v1/admin/users/{login}"
        good(self._desk().patch(path, json={"must_change_password": False}))
        body = {"name": "mine", "scopes": ["read:user"]}
        owner = self.client(self.url, auth=(login, password))
        return str(good(owner.post(f"/api/v1/users/{login}/tokens", json=body)).json()["sha1"])

    def token_works(self, token: str) -> bool:
        owner = self.client(self.url, headers={"Authorization": f"token {token}"})
        return owner.get("/api/v1/user").status_code == 200

    def remove(self, external_id: str) -> None:
        good(self._desk().delete(f"/api/v1/admin/users/{external_id}"))


class GrafanaPlace(Place):
    weak, strong, unknown_id = "viewer", "admin", "999999"

    def __init__(self, store: SecretStore) -> None:
        super().__init__()
        self.url = os.environ["DESK_GRAFANA_URL"]
        self.connector = Grafana(self.url, store, "ops/services/grafana")
        self._store = store

    def visit(self, login: str, password: str) -> Visit | None:
        browser = Browser(self.client(self.url))
        answer = browser.post("/login", json={"user": login, "password": password})
        if answer.status_code != 200:
            return None
        return Visit(lambda: browser.get("/api/user").status_code == 200)

    def remove(self, external_id: str) -> None:
        secret = self._store.read("ops/services/grafana").values
        desk = self.client(self.url, auth=(secret["login"], secret["current"]))
        good(desk.delete(f"/api/admin/users/{external_id}"))


class MattermostPlace(Place):
    weak, strong, unknown_id = "member", "admin", "a" * 26

    def __init__(self, store: SecretStore) -> None:
        super().__init__()
        self.url = f"{os.environ['DESK_MATTERMOST_URL']}/api/v4"
        team = os.environ["DESK_MATTERMOST_TEAM"]
        self.connector = Mattermost(
            os.environ["DESK_MATTERMOST_URL"], team, store, "ops/services/mattermost"
        )
        self._store = store

    def _session(self, token: str) -> httpx.Client:
        return self.client(self.url, headers={"Authorization": f"Bearer {token}"})

    def _desk(self) -> httpx.Client:
        return self._session(self._store.read("ops/services/mattermost").values["current"])

    def visit(self, login: str, password: str) -> Visit | None:
        form = {"login_id": login, "password": password}
        answer = self.client(self.url).post("/users/login", json=form)
        if answer.status_code != 200:
            return None
        session = self._session(answer.headers["token"])
        return Visit(lambda: session.get("/users/me").status_code == 200)

    def make_token(self, external_id: str, login: str, password: str) -> str:
        made = self._desk().post(f"/users/{external_id}/tokens", json={"description": "mine"})
        return str(good(made).json()["token"])

    def token_works(self, token: str) -> bool:
        return self._session(token).get("/users/me").status_code == 200

    def remove(self, external_id: str) -> None:
        # Mattermost deletes nobody over its API unless told to in its settings.
        good(self._desk().delete(f"/users/{external_id}"))


class KeycloakPlace(Place):
    weak, strong = "employee", "operator"
    unknown_id = "00000000-0000-0000-0000-000000000000"

    def __init__(self, store: SecretStore) -> None:
        super().__init__()
        self.url = os.environ["DESK_KEYCLOAK_URL"]
        self.realm = os.environ["DESK_KEYCLOAK_REALM"]
        self.keycloak = Keycloak(
            self.url, self.realm, store, "ops/services/keycloak",
            ranked=("employee", "auditor", "operator"), second_factor={"auditor", "operator"},
        )  # fmt: skip
        self.connector = self.keycloak
        self.asked_for: list[str] = []  # what the last visitor had to set up

    def visit(self, login: str, password: str) -> Visit | None:
        """The whole way through the sign-in pages, to the code that the desk would get."""
        browser = Browser(self.client(self.url))
        self.asked_for = []
        page = self._knock(browser)
        answer = browser.post(_action(page), data={"username": login, "password": password})
        if answer.status_code == 200 and "kc-form-login" in answer.text:
            return None
        while answer.status_code < 400:
            where = answer.headers.get("location", "")
            if "/oidc/callback/" in where:
                return Visit(lambda: self._knock(browser).status_code == 302)
            page = browser.get(where) if where else answer
            answer = browser.post(_action(page), data=self._fill_in(page.text))
        raise AssertionError(f"keycloak: the sign-in ended with {answer.status_code}")

    def _knock(self, browser: Browser) -> httpx.Response:
        """Open the desk's sign-in. Somebody with a live session is sent straight back."""
        params = {
            "client_id": "desk", "response_type": "code", "scope": "openid", "state": "x",
            "redirect_uri": "http://localhost:8400/oidc/callback/",
            "code_challenge": secrets.token_urlsafe(32), "code_challenge_method": "S256",
        }  # fmt: skip
        path = f"/realms/{self.realm}/protocol/openid-connect/auth"
        return good(browser.get(path, params=params))

    def _fill_in(self, page: str) -> dict[str, str]:
        if 'name="password-new"' in page:
            self.asked_for.append("password")
            chosen = secrets.token_urlsafe(24)
            return {"password-new": chosen, "password-confirm": chosen}
        if found := re.search(r'name="totpSecret" value="([^"]+)"', page):
            self.asked_for.append("second factor")
            return {
                "totpSecret": found[1], "totp": one_time_code(found[1].encode()),
                "userLabel": "phone",
            }  # fmt: skip
        raise AssertionError("keycloak: a page that this test does not know")

    def remove(self, external_id: str) -> None:
        session = self.keycloak._sign_in()
        self.keycloak._call(session, "DELETE", f"/users/{external_id}")


def _action(page: httpx.Response) -> str:
    found = re.search(r'<form[^>]* action="([^"]+)"', good(page).text)
    assert found, "a page without a form"
    return html.unescape(found[1])


def one_time_code(secret: bytes, at: float | None = None) -> str:
    """RFC 6238 with the usual settings: SHA-1, six digits, thirty seconds."""
    moment = time.time() if at is None else at
    digest = hmac.new(secret, struct.pack(">Q", int(moment // 30)), hashlib.sha1).digest()
    start = digest[-1] & 15
    number = struct.unpack(">I", digest[start : start + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


REAL: dict[str, Callable[[SecretStore], Place]] = {
    "keycloak": KeycloakPlace,
    "gitea": GiteaPlace,
    "mattermost": MattermostPlace,
    "grafana": GrafanaPlace,
}
