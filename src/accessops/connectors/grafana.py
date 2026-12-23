"""Accounts of Grafana. The desk signs in as its own server administrator there: Grafana does
not let a service account create or close people."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from accessops.connectors.http import Api
from accessops.core.access import Account
from accessops.ports import AlreadyThere, NewAccount, OutsideError, Refused, SecretStore

PAGE = 100
ORG_ROLES = {"viewer": "Viewer", "editor": "Editor", "admin": "Admin"}


class _User(BaseModel):
    id: int
    login: str
    email: str
    is_server_admin: bool = Field(alias="isAdmin")
    disabled: bool = Field(alias="isDisabled")
    last_seen: datetime = Field(alias="lastSeenAt")
    created: datetime


class _Member(BaseModel):
    user_id: int = Field(alias="userId")
    role: str


class _Created(BaseModel):
    id: int


class Grafana:
    def __init__(self, url: str, secrets: SecretStore, kept_in: str) -> None:
        self._api = Api("grafana", url)
        self._secrets = secrets
        self._kept_in = kept_in

    def accounts(self) -> list[Account]:
        auth = self._auth()
        names = {org_role: role for role, org_role in ORG_ROLES.items()}
        members = self._api.read(list[_Member], "/api/org/users", auth=auth)
        roles = {member.user_id: names.get(member.role) for member in members}
        users: list[_User] = []
        while True:
            params = {"perpage": PAGE, "page": len(users) // PAGE + 1}
            page = self._api.read(list[_User], "/api/users", params=params, auth=auth)
            users += page
            if len(page) < PAGE:
                break
        return [
            Account(
                external_id=str(user.id),
                login=user.login,
                email=user.email,
                # A server administrator can do more than any role, so it counts as the strongest.
                role="admin" if user.is_server_admin else roles.get(user.id),
                active=not user.disabled,
                # Grafana dates the first visit ten years before the account until it happens.
                last_seen=user.last_seen if user.last_seen >= user.created else None,
            )
            for user in users
        ]

    def create(self, who: NewAccount, role: str, first_password: str) -> str:
        body = {
            "login": who.login,
            "email": who.email,
            "name": f"{who.first_name} {who.last_name}".strip(),
            "password": first_password,
        }
        auth = self._auth()
        answer = self._api.call("POST", "/api/admin/users", also={412}, json=body, auth=auth)
        if answer.status_code == 412:
            raise AlreadyThere(f"grafana: an account like {who.login} exists")
        external_id = str(self._api.parse(_Created, answer).id)
        try:
            self.set_role(external_id, role)
        except OutsideError:
            self.disable(external_id)  # half-made: the next comparison opens it properly
            raise
        return external_id

    def enable(self, external_id: str) -> None:
        self._admin("POST", external_id, "enable")

    def set_role(self, external_id: str, role: str) -> None:
        self._need(external_id)
        # Somebody may have been made a server administrator by hand; no role includes that.
        self._admin("PUT", external_id, "permissions", json={"isGrafanaAdmin": False})
        path = f"/api/org/users/{external_id}"
        self._api.call("PATCH", path, json={"role": ORG_ROLES[role]}, auth=self._auth())

    def set_first_password(self, external_id: str, password: str) -> None:
        self._need(external_id)
        self._admin("PUT", external_id, "password", json={"password": password})

    def disable(self, external_id: str) -> None:
        self._admin("POST", external_id, "disable")
        self._admin("POST", external_id, "logout")

    def _need(self, external_id: str) -> None:
        """Grafana answers 500 when it is told to change somebody it does not know."""
        self._api.call("GET", f"/api/users/{external_id}", auth=self._auth())

    def _admin(self, method: str, external_id: str, what: str, **options: Any) -> None:
        path = f"/api/admin/users/{external_id}/{what}"
        self._api.call(method, path, auth=self._auth(), **options)

    def _auth(self) -> tuple[str, str]:
        secret = self._secrets.read(self._kept_in).values
        return secret["login"], secret["current"]


class GrafanaPassword:
    """The desk's own password in Grafana."""

    def __init__(self, url: str, login: str) -> None:
        self._api = Api("grafana", url)
        self._login = login

    def change(self, current: str, new: str) -> None:
        body = {"oldPassword": current, "newPassword": new}
        self._api.call("PUT", "/api/user/password", json=body, auth=(self._login, current))

    def works(self, value: str) -> bool:
        try:
            self._api.call("GET", "/api/user", auth=(self._login, value))
        except Refused:
            return False
        return True
