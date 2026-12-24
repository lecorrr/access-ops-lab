from collections.abc import Mapping
from datetime import timedelta

from accessops.ports import IssuedToken, NotThere, OutsideError, Refused, Secret


class FakeSecrets:
    """Versioned values with check-and-set, like the KV engine of OpenBao."""

    def __init__(self) -> None:
        self._versions: dict[str, dict[int, dict[str, str]]] = {}

    def read(self, path: str) -> Secret:
        versions = self._versions.get(path)
        if not versions:
            raise NotThere(f"no secret at {path}")
        newest = max(versions)
        return Secret(dict(versions[newest]), newest)

    def write(self, path: str, values: Mapping[str, str], replaces: int) -> int:
        versions = self._versions.setdefault(path, {})
        if max(versions, default=0) != replaces:
            raise OutsideError(f"{path}: somebody else has changed it")
        versions[replaces + 1] = dict(values)
        return replaces + 1

    def forget_before(self, path: str, version: int) -> None:
        versions = self._versions.get(path, {})
        self._versions[path] = {
            number: values for number, values in versions.items() if number >= version
        }

    def kept_versions(self, path: str) -> list[int]:
        return sorted(self._versions.get(path, {}))


class FakeEnvelopes:
    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self.lives: dict[str, timedelta] = {}  # as asked for; the fake itself forgets nothing

    def put(self, path: str, value: str, lives: timedelta) -> None:
        if lives <= timedelta(0):
            raise ValueError("an envelope that has already expired")
        self._values[path] = value
        self.lives[path] = lives

    def take(self, path: str) -> str:
        try:
            return self._values.pop(path)
        except KeyError as error:
            raise NotThere(f"no envelope at {path}") from error

    def discard(self, path: str) -> None:
        self._values.pop(path, None)

    def paths(self) -> list[str]:
        return sorted(self._values)


class FakePassword:
    """An account of our own that can change its own password."""

    def __init__(self, password: str) -> None:
        self.password = password

    def change(self, current: str, new: str) -> None:
        if not self.works(current):
            raise Refused("wrong password")
        self.password = new

    def works(self, value: str) -> bool:
        return value == self.password


class FakeTokens:
    """An account whose tokens the service makes up."""

    def __init__(self, *tokens: str) -> None:
        self.live = {f"token-{number}": value for number, value in enumerate(tokens, start=1)}
        self._made = len(tokens)

    def issue(self, current: str, label: str) -> IssuedToken:
        if not self.works(current):
            raise Refused("wrong token")
        self._made += 1
        issued = IssuedToken(f"token-{self._made}", f"value-{self._made}")
        self.live[issued.token_id] = issued.value
        return issued

    def works(self, value: str) -> bool:
        return value in self.live.values()

    def revoke_others(self, current: str, keep: str) -> int:
        if not self.works(current):
            raise Refused("wrong token")
        others = [token_id for token_id in self.live if token_id != keep]
        for token_id in others:
            del self.live[token_id]
        return len(others)
