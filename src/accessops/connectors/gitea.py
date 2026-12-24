"""Accounts of the code server. The desk signs in as its own administrator there.

It needs the password, not a token: only an administrator who signs in with a password may see
and delete other people's tokens, and a closed account whose tokens stay would work again the
day it is opened.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from accessops.connectors.http import Api
from accessops.core.access import Account
from accessops.ports import AlreadyThere, NewAccount, OutsideError, Refused, SecretStore

PAGE = 50
ADMIN = "admin"
DEVELOPER = "developer"


class _User(BaseModel):
    login: str
    email: str
    is_admin: bool
    active: bool
    prohibit_login: bool
    last_login: datetime


class _Token(BaseModel):
    id: int


class Gitea:
    """External ids are logins: every administrative call takes one."""

    def __init__(self, url: str, secrets: SecretStore, kept_in: str) -> None:
        self._api = Api("gitea", url)
        self._secrets = secrets
        self._kept_in = kept_in

    def accounts(self) -> list[Account]:
        return [
            Account(
                external_id=user.login,
                login=user.login,
                email=user.email,
                role=ADMIN if user.is_admin else DEVELOPER,
                active=user.active and not user.prohibit_login,
                # Gitea writes 1970 for somebody who has never signed in.
                last_seen=user.last_login if user.last_login.year > 1970 else None,
            )
            for user in self._pages(list[_User], "/api/v1/admin/users")
        ]

    def create(self, who: NewAccount, role: str, first_password: str) -> str:
        body = {
            "username": who.login,
            "email": who.email,
            "full_name": f"{who.first_name} {who.last_name}".strip(),
            "password": first_password,
            "must_change_password": True,
        }
        answer = self._api.call(
            "POST", "/api/v1/admin/users", also={409, 422}, json=body, auth=self._auth()
        )
        # Before 28.0 a taken login and a taken address were a 422 like any other mistake. Both are
        # understood, so that Gitea can be updated, and put back, under a running desk.
        if answer.status_code == 409 or "already" in str(answer.json().get("message", "")):
            raise AlreadyThere(f"gitea: an account like {who.login} exists")
        if answer.status_code == 422:
            raise OutsideError(f"gitea: the account {who.login} was not accepted")
        if role == ADMIN:
            try:
                self.set_role(who.login, role)
            except OutsideError:
                self.disable(who.login)  # half-made: the next comparison opens it properly
                raise
        return who.login

    def enable(self, external_id: str) -> None:
        self._change(external_id, active=True, prohibit_login=False)

    def set_role(self, external_id: str, role: str) -> None:
        self._change(external_id, admin=role == ADMIN)

    def set_first_password(self, external_id: str, password: str) -> None:
        self._change(external_id, password=password, must_change_password=True)

    def disable(self, external_id: str) -> None:
        self._change(external_id, active=False, prohibit_login=True, admin=False)
        path = f"/api/v1/users/{external_id}/tokens"
        for token in self._pages(list[_Token], path):
            self._api.call("DELETE", f"{path}/{token.id}", auth=self._auth())

    def _pages[T](self, shape: type[list[T]], path: str) -> list[T]:
        auth = self._auth()
        rows: list[T] = []
        while True:
            params = {"page": len(rows) // PAGE + 1, "limit": PAGE}
            page = self._api.read(shape, path, params=params, auth=auth)
            rows += page
            if len(page) < PAGE:
                return rows

    def _change(self, login: str, **values: Any) -> None:
        path = f"/api/v1/admin/users/{login}"
        self._api.call("PATCH", path, json=values, auth=self._auth())

    def _auth(self) -> tuple[str, str]:
        secret = self._secrets.read(self._kept_in).values
        return secret["login"], secret["current"]


class GiteaPassword:
    """The desk's own password on the code server."""

    def __init__(self, url: str, login: str) -> None:
        self._api = Api("gitea", url)
        self._login = login

    def change(self, current: str, new: str) -> None:
        self._api.call(
            "PATCH",
            f"/api/v1/admin/users/{self._login}",
            json={"password": new, "must_change_password": False},
            auth=(self._login, current),
        )

    def works(self, value: str) -> bool:
        try:
            self._api.call("GET", "/api/v1/user", auth=(self._login, value))
        except Refused:
            return False
        return True
