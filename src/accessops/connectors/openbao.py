"""Passwords of the services, and the envelopes with first passwords, in OpenBao."""

import threading
import time
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import httpx
from pydantic import BaseModel

from accessops.connectors.http import Api
from accessops.ports import OutsideError, Refused, Secret


class _Auth(BaseModel):
    client_token: str
    lease_duration: int


class _Login(BaseModel):
    auth: _Auth


class _Version(BaseModel):
    version: int


class _Stored(BaseModel):
    data: dict[str, str]
    metadata: _Version


class _StoredAnswer(BaseModel):
    data: _Stored


class _WrittenAnswer(BaseModel):
    data: _Version


class _VersionState(BaseModel):
    destroyed: bool


class _History(BaseModel):
    versions: dict[int, _VersionState]


class _HistoryAnswer(BaseModel):
    data: _History


class OpenBao:
    """The desk's session: it lasts minutes and is taken anew when it ends."""

    def __init__(self, url: str, role_id: str, secret_id: str) -> None:
        self.api = Api("openbao", url)
        self._login = {"role_id": role_id, "secret_id": secret_id}
        self._token = ""
        self._good_until = 0.0
        self._lock = threading.Lock()

    def call(self, method: str, path: str, **options: Any) -> httpx.Response:
        token = self._current()
        try:
            return self.api.call(method, path, headers={"X-Vault-Token": token}, **options)
        except Refused:
            # The token may have been revoked before its time. With a fresh one, no means no.
            fresh = self._current(not_this=token)
            return self.api.call(method, path, headers={"X-Vault-Token": fresh}, **options)

    def _current(self, not_this: str = "") -> str:
        with self._lock:
            if self._token in {"", not_this} or time.monotonic() >= self._good_until:
                answer = self.api.call("POST", "/v1/auth/approle/login", json=self._login)
                auth = self.api.parse(_Login, answer).auth
                self._token = auth.client_token
                # Renewed well before the end, so that no call starts with a dying token.
                self._good_until = time.monotonic() + auth.lease_duration * 0.8
            return self._token


def _address(kind: str, path: str) -> str:
    """`ops/services/gitea` in the register is `/v1/ops/<kind>/services/gitea` in the API."""
    mount, _, inside = path.partition("/")
    return f"/v1/{mount}/{kind}/{inside}"


class BaoSecrets:
    def __init__(self, bao: OpenBao) -> None:
        self._bao = bao

    def read(self, path: str) -> Secret:
        answer = self._bao.call("GET", _address("data", path))
        stored = self._bao.api.parse(_StoredAnswer, answer).data
        return Secret(stored.data, stored.metadata.version)

    def write(self, path: str, values: Mapping[str, str], replaces: int) -> int:
        body = {"options": {"cas": replaces}, "data": dict(values)}
        answer = self._bao.call("POST", _address("data", path), also={400}, json=body)
        if answer.status_code == 400:
            raise OutsideError(f"openbao: {path}: somebody else has changed it")
        return self._bao.api.parse(_WrittenAnswer, answer).data.version

    def forget_before(self, path: str, version: int) -> None:
        answer = self._bao.call("GET", _address("metadata", path))
        history = self._bao.api.parse(_HistoryAnswer, answer).data.versions
        old = [
            number for number, state in history.items() if number < version and not state.destroyed
        ]
        if old:
            self._bao.call("PUT", _address("destroy", path), json={"versions": old})


class BaoEnvelopes:
    """Each envelope is a secret with one version that OpenBao itself deletes in time."""

    def __init__(self, bao: OpenBao, mount: str = "envelopes") -> None:
        self._bao = bao
        self._mount = mount

    def put(self, path: str, value: str, lives: timedelta) -> None:
        seconds = int(lives.total_seconds())
        if seconds < 1:
            raise ValueError("an envelope that has already expired")
        where = f"{self._mount}/{path}"
        limits = {"max_versions": 1, "delete_version_after": f"{seconds}s"}
        self._bao.call("POST", _address("metadata", where), json=limits)
        self._bao.call("POST", _address("data", where), json={"data": {"value": value}})

    def take(self, path: str) -> str:
        answer = self._bao.call("GET", _address("data", f"{self._mount}/{path}"))
        value = self._bao.api.parse(_StoredAnswer, answer).data.data["value"]
        # Destroyed before it is shown: if this fails, nobody has seen it.
        self.discard(path)
        return value

    def discard(self, path: str) -> None:
        self._bao.call("DELETE", _address("metadata", f"{self._mount}/{path}"))
