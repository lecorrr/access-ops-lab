"""People of the sign-in service. Each role of the register is a group of the realm."""

from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

from accessops.connectors.http import Api
from accessops.core.access import Account
from accessops.ports import AlreadyThere, NewAccount, OutsideError, SecretStore

PAGE = 100


class _Token(BaseModel):
    access_token: str


class _User(BaseModel):
    id: str
    username: str
    email: str = ""
    enabled: bool


class _Group(BaseModel):
    id: str
    name: str


class _Event(BaseModel):
    time: int  # milliseconds


class Keycloak:
    """Signs in as a client that may manage people and nothing else in the realm."""

    def __init__(
        self,
        url: str,
        realm: str,
        secrets: SecretStore,
        kept_in: str,
        ranked: Sequence[str],
        second_factor: Collection[str],
    ) -> None:
        self._api = Api("keycloak", url)
        self._realm = realm
        self._secrets = secrets
        self._kept_in = kept_in
        self._ranked = ranked  # the groups, weakest first
        self._second_factor = second_factor  # groups whose members sign in with a second factor

    def accounts(self) -> list[Account]:
        session = self._sign_in()
        roles: dict[str, str] = {}
        for role, group_id in self._groups(session).items():  # weakest first, the last one stays
            for user in self._pages(session, f"/groups/{group_id}/members"):
                roles[user.id] = role
        return [
            Account(
                external_id=user.id,
                login=user.username,
                email=user.email,
                role=roles.get(user.id),
                active=user.enabled,
                last_seen=self._last_seen(session, user.id),
            )
            for user in self._pages(session, "/users")
        ]

    def create(self, who: NewAccount, role: str, first_password: str) -> str:
        session = self._sign_in()
        actions = ["CONFIGURE_TOTP"] if role in self._second_factor else []
        body = {
            "username": who.login,
            "email": who.email,
            "emailVerified": True,
            "firstName": who.first_name,
            "lastName": who.last_name,
            "enabled": True,
            "groups": [f"/{role}"],
            "requiredActions": actions,
            "credentials": [_temporary(first_password)],
        }
        try:
            answer = self._call(session, "POST", "/users", json=body)
        except AlreadyThere as error:
            raise AlreadyThere(f"keycloak: an account like {who.login} exists") from error
        return str(answer.headers["Location"]).rsplit("/", 1)[1]

    def enable(self, external_id: str) -> None:
        self._call(self._sign_in(), "PUT", f"/users/{external_id}", json={"enabled": True})

    def set_role(self, external_id: str, role: str) -> None:
        session = self._sign_in()
        groups = self._groups(session)
        # What is taken away goes first: stopping half-way leaves fewer rights, never more.
        for name, group_id in groups.items():
            if name != role:
                self._call(session, "DELETE", f"/users/{external_id}/groups/{group_id}")
        self._call(session, "PUT", f"/users/{external_id}/groups/{groups[role]}")
        if role in self._second_factor:
            self._ask_for_second_factor(session, external_id)

    def set_first_password(self, external_id: str, password: str) -> None:
        path = f"/users/{external_id}/reset-password"
        self._call(self._sign_in(), "PUT", path, json=_temporary(password))

    def disable(self, external_id: str) -> None:
        session = self._sign_in()
        self._call(session, "PUT", f"/users/{external_id}", json={"enabled": False})
        self._call(session, "POST", f"/users/{external_id}/logout")

    # --- the calls behind them

    def _sign_in(self) -> dict[str, str]:
        """A token for this one task, so that a changed client secret is used at once."""
        secret = self._secrets.read(self._kept_in).values
        answer = self._api.call(
            "POST",
            f"/realms/{self._realm}/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": secret["client_id"],
                "client_secret": secret["current"],
                # Since 26.8 the admin API takes only tokens that asked for it by name.
                "scope": "kc-admin-api",
            },
        )
        token = self._api.parse(_Token, answer).access_token
        return {"Authorization": f"Bearer {token}"}

    def _call(self, session: dict[str, str], method: str, path: str, **options: Any) -> Any:
        return self._api.call(
            method, f"/admin/realms/{self._realm}{path}", headers=session, **options
        )

    def _pages(self, session: dict[str, str], path: str) -> list[_User]:
        users: list[_User] = []
        while True:
            params = {"first": len(users), "max": PAGE, "briefRepresentation": "true"}
            answer = self._call(session, "GET", path, params=params)
            page = self._api.parse(list[_User], answer)
            users += page
            if len(page) < PAGE:
                return users

    def _groups(self, session: dict[str, str]) -> dict[str, str]:
        """Role -> id of its group, weakest first."""
        answer = self._call(session, "GET", "/groups", params={"max": PAGE})
        found = {group.name: group.id for group in self._api.parse(list[_Group], answer)}
        if missing := [role for role in self._ranked if role not in found]:
            raise OutsideError(f"keycloak: the realm has no group {', '.join(missing)}")
        return {role: found[role] for role in self._ranked}

    def _last_seen(self, session: dict[str, str], user_id: str) -> datetime | None:
        params: dict[str, Any] = {"type": "LOGIN", "user": user_id, "max": 1}
        answer = self._call(session, "GET", "/events", params=params)
        events = self._api.parse(list[_Event], answer)
        return datetime.fromtimestamp(events[0].time / 1000, tz=UTC) if events else None

    def _ask_for_second_factor(self, session: dict[str, str], user_id: str) -> None:
        credentials = self._call(session, "GET", f"/users/{user_id}/credentials").json()
        if not any(one["type"] == "otp" for one in credentials):
            body = {"requiredActions": ["CONFIGURE_TOTP"]}
            self._call(session, "PUT", f"/users/{user_id}", json=body)


def _temporary(password: str) -> dict[str, Any]:
    """Keycloak makes the person choose their own one at the first sign-in."""
    return {"type": "password", "value": password, "temporary": True}
