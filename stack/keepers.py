#!/usr/bin/env python3
"""Who may read the passwords of the services in OpenBao, for the day when the desk cannot.

    uv run stack/keepers.py in oksana.hrytsenko      they type a password that nobody else sees
    uv run stack/keepers.py out oksana.hrytsenko     and the sessions they have open end
    uv run stack/keepers.py list                     the user list, in the form the desk reads
    uv run stack/keepers.py read oksana.hrytsenko services/gitea     with the keeper's password

The first three act as root-admin from .env. That account opens the door and reads no password
itself; what it does is in the log of OpenBao, like everything else there.
"""

import argparse
import csv
import getpass
import io
import re
import sys
from types import TracebackType
from typing import Any, Self

import httpx
from bootstrap import read_env

from accessops.connectors.tables import USER_COLUMNS

OPENBAO = "http://localhost:8407"
EMERGENCY = "root-admin"
MIN_LENGTH = 15  # there is no second factor here


class Door:
    def __init__(self, login: str, password: str, url: str = OPENBAO) -> None:
        # trust_env: these calls carry passwords and must not go through a proxy.
        self._bao = httpx.Client(base_url=f"{url}/v1", trust_env=False, timeout=30)
        entered = self.call("POST", f"/auth/userpass/login/{login}", password=password)
        self._bao.headers["X-Vault-Token"] = entered["auth"]["client_token"]

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:  # fmt: skip
        self.call("POST", "/auth/token/revoke-self")
        self.close()

    def close(self) -> None:
        self._bao.close()

    def names(self) -> list[str]:
        keys: list[str] = self.call("LIST", "/auth/userpass/users")["data"]["keys"]
        return [name for name in keys if name != EMERGENCY]

    def let_in(self, name: str, password: str) -> None:
        path = f"/auth/userpass/users/{name}"
        self.call("POST", path, password=password, token_policies=["keeper"])

    def show_out(self, name: str) -> None:
        self.call("DELETE", f"/auth/userpass/users/{name}")
        # Without this a session that is open now would go on reading for up to an hour.
        self.call("PUT", f"/sys/leases/revoke-prefix/auth/userpass/login/{name}", sync=True)

    def read(self, path: str) -> str:
        return str(self.call("GET", f"/ops/data/{path}")["data"]["data"]["current"])

    def call(self, method: str, path: str, **body: Any) -> Any:
        answer = self._bao.request(method, path, json=body or None)
        if answer.is_error:
            said = ", ".join(answer.json().get("errors", [])) or "nothing is there"
            raise SystemExit(f"OpenBao, {path}: {said.strip()}")
        return answer.json() if answer.content else None


def table(names: list[str]) -> str:
    """A list of names is all that OpenBao can give: no addresses, and no day of the last visit."""
    text = io.StringIO()
    rows = csv.writer(text, lineterminator="\n")
    rows.writerow(USER_COLUMNS)
    rows.writerows([name, "", "keeper", "true", ""] for name in names)
    return text.getvalue()


def typed(what: str) -> str:
    return getpass.getpass(f"{what}: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")


def new_password() -> str:
    password = typed(f"A new password, {MIN_LENGTH} characters or more")
    if len(password) < MIN_LENGTH:
        raise SystemExit(f"fewer than {MIN_LENGTH} characters")
    if typed("Once more") != password:
        raise SystemExit("these are two different passwords")
    return password


def login(text: str) -> str:
    if text == EMERGENCY or not re.fullmatch(r"[a-z][a-z0-9.-]*", text):
        raise argparse.ArgumentTypeError(f"{text} is not somebody's login")
    return text


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    what = parser.add_subparsers(dest="what", required=True)
    for name in ("in", "out", "list", "read"):
        command = what.add_parser(name)
        if name != "list":
            command.add_argument("login", type=login)
        if name == "read":
            command.add_argument("path", help="such as services/gitea or databases/backup")
    chosen = parser.parse_args()
    if chosen.what == "read":
        with Door(chosen.login, typed("Password")) as door:
            print(door.read(chosen.path))
        return 0
    password = new_password() if chosen.what == "in" else ""
    with Door(EMERGENCY, read_env()["OPENBAO_ADMIN_PASSWORD"]) as door:
        if chosen.what == "list":
            print(table(door.names()), end="")
        elif chosen.what == "in":
            door.let_in(chosen.login, password)
            print(f"{chosen.login} may read the passwords of the services now")
        elif chosen.login in door.names():
            door.show_out(chosen.login)
            print(f"{chosen.login} is out, and so are the sessions they had")
        else:
            raise SystemExit(f"{chosen.login} is not a keeper")
    return 0


if __name__ == "__main__":
    sys.exit(main())
