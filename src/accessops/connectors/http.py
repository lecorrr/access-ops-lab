"""JSON over HTTP: a timeout on every call, and failures in the desk's own words."""

from collections.abc import Collection
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from accessops.ports import AlreadyThere, NotThere, OutsideError, Refused, Unavailable

KINDS: dict[int, type[OutsideError]] = {
    401: Refused,
    403: Refused,
    404: NotThere,
    409: AlreadyThere,
    429: Unavailable,
}


class Api:
    """One service. Messages name the service and the call, never a body or a header."""

    def __init__(self, name: str, url: str, outside_our_network: bool = False) -> None:
        self.name = name
        self._client = httpx.Client(
            base_url=url,
            timeout=httpx.Timeout(15, connect=5),
            # Calls between our own services must not go through a proxy that the environment
            # happens to name: they carry passwords.
            trust_env=outside_our_network,
            follow_redirects=outside_our_network,
        )

    def close(self) -> None:
        self._client.close()

    def call(
        self, method: str, path: str, also: Collection[int] = (), **options: Any
    ) -> httpx.Response:
        """Return a successful answer, or one whose status the caller wants to judge itself."""
        try:
            answer = self._client.request(method, path, **options)
        except httpx.HTTPError as error:
            problem = f"{self.name}: {method} {path}: {type(error).__name__}"
            raise Unavailable(problem) from error
        if answer.is_success or answer.status_code in also:
            return answer
        kind = KINDS.get(
            answer.status_code, Unavailable if answer.is_server_error else OutsideError
        )
        raise kind(f"{self.name}: {method} {path} answered {answer.status_code}")

    def read[T](self, shape: type[T], path: str, **options: Any) -> T:
        """GET something and check that it has the shape we rely on."""
        return self.parse(shape, self.call("GET", path, **options))

    def parse[T](self, shape: type[T], answer: httpx.Response) -> T:
        try:
            return _adapter(shape).validate_json(answer.content)
        except ValidationError as error:
            first = error.errors(include_input=False, include_url=False)[0]
            place = ".".join(str(part) for part in first["loc"]) or "the answer"
            call = f"{answer.request.method} {answer.request.url.path}"
            # From None: pydantic's own message quotes the answer.
            raise OutsideError(f"{self.name}: {call}: {place}: {first['msg']}") from None


_adapters: dict[Any, TypeAdapter[Any]] = {}


def _adapter[T](shape: type[T]) -> TypeAdapter[T]:
    if shape not in _adapters:
        _adapters[shape] = TypeAdapter(shape)
    return _adapters[shape]
