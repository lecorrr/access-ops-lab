"""Accounts of the chat, the desk's messages in it, and the token the desk does both with."""

from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel

from accessops.connectors.http import Api
from accessops.core.access import Account
from accessops.ports import (
    AlreadyThere,
    Full,
    IssuedToken,
    NewAccount,
    OutsideError,
    Refused,
    SecretStore,
)

PAGE = 200
REPORT_PAGE = 100
LONGEST_POST = 16_000  # Mattermost refuses a post over 16 383 characters
ROLES = {"member": "system_user", "admin": "system_user system_admin"}


class _User(BaseModel):
    id: str
    username: str
    email: str = ""
    roles: str
    delete_at: int = 0  # milliseconds; 0 while the account is active


class _Seen(BaseModel):
    id: str
    username: str
    last_login: int | None = None
    last_status_at: int | None = None


class _WithId(BaseModel):
    id: str


class _Token(BaseModel):
    id: str
    token: str


class _Session:
    """The API with one token, for one task."""

    def __init__(self, api: Api, token: str) -> None:
        self._api = api
        self._headers = {"Authorization": f"Bearer {token}"}

    def call(self, method: str, path: str, **options: Any) -> Any:
        return self._api.call(method, f"/api/v4{path}", headers=self._headers, **options)

    def read[T](self, shape: type[T], path: str, **options: Any) -> T:
        return self._api.parse(shape, self.call("GET", path, **options))

    def id_of(self, path: str) -> str:
        return self.read(_WithId, path).id

    def token_ids(self, user_id: str) -> list[str]:
        path = f"/users/{user_id}/tokens"
        return [one.id for one in self.read(list[_WithId], path, params={"per_page": PAGE})]

    def revoke(self, token_id: str) -> None:
        self.call("POST", "/users/tokens/revoke", json={"token_id": token_id})


class Mattermost:
    def __init__(self, url: str, team: str, secrets: SecretStore, kept_in: str) -> None:
        self._api = Api("mattermost", url)
        self._team = team
        self._secrets = secrets
        self._kept_in = kept_in

    def accounts(self) -> list[Account]:
        session = self._session()
        users: list[_User] = []
        while True:
            params = {"page": len(users) // PAGE, "per_page": PAGE}
            page = session.read(list[_User], "/users", params=params)
            users += page
            if len(page) < PAGE:
                break
        seen = self._last_seen(session)
        # Bots are listed too: one that nobody knows holds a token like any other account.
        return [
            Account(
                external_id=user.id,
                login=user.username,
                email=user.email,
                role="admin" if "system_admin" in user.roles.split() else "member",
                active=user.delete_at == 0,
                last_seen=seen.get(user.id),
            )
            for user in users
        ]

    def create(self, who: NewAccount, role: str, first_password: str) -> str:
        session = self._session()
        body = {
            "username": who.login,
            "email": who.email,
            "first_name": who.first_name,
            "last_name": who.last_name,
            "password": first_password,
        }
        answer = session.call("POST", "/users", also={400}, json=body)
        if answer.status_code == 400:
            raise _refusal(f"{who.login} was not created", answer)
        user_id = self._api.parse(_WithId, answer).id
        try:
            self._join_team(session, user_id)
            if role != "member":
                self._set_role(session, user_id, role)
        except OutsideError:
            self.disable(user_id)  # half-made: the next comparison opens it properly
            raise
        return user_id

    def enable(self, external_id: str) -> None:
        session = self._session()
        # A full server says no even about an account that is open already.
        if session.read(_User, f"/users/{external_id}").delete_at:
            path = f"/users/{external_id}/active"
            answer = session.call("PUT", path, also={400}, json={"active": True})
            if answer.status_code == 400:
                raise _refusal(f"{external_id} was not opened", answer)
        self._join_team(session, external_id)

    def set_role(self, external_id: str, role: str) -> None:
        self._set_role(self._session_about(external_id), external_id, role)

    def set_first_password(self, external_id: str, password: str) -> None:
        path = f"/users/{external_id}/password"
        self._session_about(external_id).call("PUT", path, json={"new_password": password})

    def disable(self, external_id: str) -> None:
        session = self._session()
        session.call("PUT", f"/users/{external_id}/active", json={"active": False})
        # A deactivated account's tokens sleep and wake up with it, so they are revoked.
        for token_id in session.token_ids(external_id):
            session.revoke(token_id)

    def _session(self) -> _Session:
        return _Session(self._api, self._secrets.read(self._kept_in).values["current"])

    def _session_about(self, external_id: str) -> _Session:
        """For somebody it does not know, Mattermost refuses a change with 400 or 403."""
        session = self._session()
        session.id_of(f"/users/{external_id}")
        return session

    def _join_team(self, session: _Session, user_id: str) -> None:
        team_id = session.id_of(f"/teams/name/{self._team}")
        body = {"team_id": team_id, "user_id": user_id}
        session.call("POST", f"/teams/{team_id}/members", json=body)

    @staticmethod
    def _set_role(session: _Session, user_id: str, role: str) -> None:
        session.call("PUT", f"/users/{user_id}/roles", json={"roles": ROLES[role]})

    @staticmethod
    def _last_seen(session: _Session) -> dict[str, datetime]:
        """The latest sign-in or activity. Only the report has it, and it leaves bots out."""
        seen: dict[str, datetime] = {}
        params: dict[str, Any] = {"page_size": REPORT_PAGE, "sort_column": "Username"}
        while True:
            page = session.read(list[_Seen], "/reports/users", params=params)
            for user in page:
                moment = max(user.last_login or 0, user.last_status_at or 0)
                if moment:
                    seen[user.id] = datetime.fromtimestamp(moment / 1000, tz=UTC)
            if len(page) < REPORT_PAGE:
                return seen
            params |= {"from_column_value": page[-1].username, "from_id": page[-1].id}


def _refusal(what: str, answer: httpx.Response) -> OutsideError:
    """Why it said no: Mattermost has a name for every reason."""
    reason = str(answer.json().get("id", ""))
    kind = OutsideError
    if "_exists" in reason:
        kind = AlreadyThere
    elif "user_limit" in reason:  # 250 active accounts in the free edition
        kind = Full
    return kind(f"mattermost: {what}: {reason}")


class MattermostToken:
    """The token of the desk's bot, which can issue its own successor."""

    def __init__(self, url: str) -> None:
        self._api = Api("mattermost", url)

    def issue(self, current: str, label: str) -> IssuedToken:
        session = _Session(self._api, current)
        me = session.id_of("/users/me")
        answer = session.call("POST", f"/users/{me}/tokens", json={"description": label})
        issued = self._api.parse(_Token, answer)
        return IssuedToken(issued.id, issued.token)

    def works(self, value: str) -> bool:
        try:
            _Session(self._api, value).call("GET", "/users/me")
        except Refused:
            return False
        return True

    def revoke_others(self, current: str, keep: str) -> int:
        session = _Session(self._api, current)
        others = [one for one in session.token_ids(session.id_of("/users/me")) if one != keep]
        for token_id in others:
            session.revoke(token_id)
        return len(others)


class MattermostChat:
    """Messages from the desk's bot: to a person, or to a channel it is a member of."""

    def __init__(self, url: str, team: str, secrets: SecretStore, kept_in: str) -> None:
        self._api = Api("mattermost", url)
        self._team = team
        self._secrets = secrets
        self._kept_in = kept_in

    def send(self, to: str, text: str) -> None:
        session = _Session(self._api, self._secrets.read(self._kept_in).values["current"])
        if to.startswith("#"):
            path = f"/teams/name/{self._team}/channels/name/{to.removeprefix('#')}"
            channel_id = session.id_of(path)
        else:
            pair = [session.id_of("/users/me"), session.id_of(f"/users/username/{to}")]
            answer = session.call("POST", "/channels/direct", json=pair)
            channel_id = self._api.parse(_WithId, answer).id
        for start in range(0, len(text), LONGEST_POST):
            part = text[start : start + LONGEST_POST]
            session.call("POST", "/posts", json={"channel_id": channel_id, "message": part})
