"""Live databases to copy, the throwaway one to restore into, and the password of the copier."""

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from accessops.files import checksums
from accessops.ports import NotThere, OutsideError, Refused, SecretStore, Unavailable

LONGEST = 30 * 60  # seconds one dump or restore may take
# The text of a row depends on these, and both sides of a comparison have to write it alike.
SAME_TEXT = (
    "-c TimeZone=UTC -c DateStyle=ISO -c IntervalStyle=postgres -c bytea_output=hex "
    "-c extra_float_digits=1"
)


@dataclass(frozen=True, slots=True)
class Server:
    host: str
    port: int
    user: str


def connect(server: Server, password: str, database: str) -> psycopg.Connection[Any]:
    try:
        return psycopg.connect(
            host=server.host, port=server.port, user=server.user, password=password,
            dbname=database, connect_timeout=5, options=SAME_TEXT,
        )  # fmt: skip
    except psycopg.OperationalError as error:
        where = f"postgres: {database} at {server.host}"
        if "password authentication failed" in str(error):
            raise Refused(f"{where}: the password of {server.user} is wrong") from error
        raise Unavailable(f"{where}: no connection") from error


def fingerprints(connection: psycopg.Connection[Any]) -> dict[str, str]:
    """Table -> number of rows and a sum over their contents, in any order of rows."""
    tables = connection.execute(
        "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE c.relkind = 'r' AND n.nspname <> 'information_schema' AND n.nspname !~ '^pg_'"
        " ORDER BY 1, 2"
    ).fetchall()
    result = {}
    for schema, table in tables:
        query = sql.SQL(
            "SELECT count(*), coalesce(sum(hashtextextended(t::text, 0)::numeric), 0) FROM {} t"
        ).format(sql.Identifier(schema, table))
        row = connection.execute(query).fetchone()
        assert row is not None  # noqa: S101 - an aggregate always returns a row
        result[f"{schema}.{table}"] = f"{row[0]} rows, {row[1]}"
    return result


def _run(command: Sequence[str], password: str) -> None:
    environment = {"PATH": os.environ.get("PATH", ""), "PGPASSWORD": password}
    try:
        done = subprocess.run(  # noqa: S603 - fixed programs, no shell
            command, env=environment, capture_output=True, text=True, timeout=LONGEST, check=False
        )
    except subprocess.TimeoutExpired as error:
        raise Unavailable(f"{command[0]}: no end after {LONGEST} s") from error
    if done.returncode:
        # The first line says what went wrong; the rest can quote statements.
        said = done.stderr.strip().splitlines()[:1]
        raise OutsideError(f"{command[0]} failed: {''.join(said)[:300]}")


@dataclass(frozen=True, slots=True)
class LiveFolder:
    path: Path
    skip: frozenset[str] = frozenset()  # what the service makes anew by itself


class PostgresDumper:
    """Signs in as a role that reads everything and changes nothing."""

    def __init__(
        self,
        server: Server,
        secrets: SecretStore,
        kept_in: str,
        folders: Mapping[str, LiveFolder],
    ) -> None:
        self._server = server
        self._secrets = secrets
        self._kept_in = kept_in
        self._folders = folders

    def dump_database(self, name: str, folder: Path) -> dict[str, str]:
        password = self._secrets.read(self._kept_in).values["current"]
        with closing(connect(self._server, password, name)) as connection:
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            connection.read_only = True
            row = connection.execute("SELECT pg_export_snapshot()").fetchone()
            assert row is not None  # noqa: S101 - the function always returns a row
            _run(
                [
                    "pg_dump", "--format=custom", "--no-password", f"--snapshot={row[0]}",
                    f"--host={self._server.host}", f"--port={self._server.port}",
                    f"--username={self._server.user}", f"--file={folder / name}.dump",
                    f"--dbname={name}",
                ],
                password,
            )  # fmt: skip
            # Counted in the same snapshot: people keep working while the dump is written.
            return fingerprints(connection)

    def copy_files(self, name: str, folder: Path) -> dict[str, str]:
        if name not in self._folders:
            raise NotThere(f"no folder is known under the name {name}")
        live = self._folders[name]
        if not live.path.is_dir():
            raise Unavailable(f"{live.path} is not mounted")

        def skipped(directory: str, names: list[str]) -> set[str]:
            inside = Path(directory).relative_to(live.path)
            return {one for one in names if (inside / one).as_posix() in live.skip}

        try:
            shutil.copytree(live.path, folder, symlinks=True, ignore=skipped, dirs_exist_ok=True)
        except (shutil.Error, OSError) as error:
            raise OutsideError(f"{live.path}: not everything could be copied") from error
        return checksums(folder)


class PostgresScratch:
    """A separate server whose data lives in memory and is thrown away after every drill."""

    NAME = "drill"

    def __init__(self, server: Server, password: str) -> None:
        self._server = server
        self._password = password

    def restore(self, dump: Path) -> dict[str, str]:
        if not dump.is_file():
            raise NotThere(f"{dump.name} is not in the copy")
        self._drop()
        self._maintain("CREATE DATABASE {}")
        try:
            _run(
                [
                    "pg_restore", "--exit-on-error", "--no-owner", "--no-privileges",
                    "--no-password", f"--host={self._server.host}", f"--port={self._server.port}",
                    f"--username={self._server.user}", f"--dbname={self.NAME}", str(dump),
                ],
                self._password,
            )  # fmt: skip
            with closing(connect(self._server, self._password, self.NAME)) as connection:
                return fingerprints(connection)
        finally:
            self._drop()

    def _drop(self) -> None:
        self._maintain("DROP DATABASE IF EXISTS {} WITH (FORCE)")

    def _maintain(self, statement: str) -> None:
        with closing(connect(self._server, self._password, "postgres")) as connection:
            connection.autocommit = True
            connection.execute(sql.SQL(statement).format(sql.Identifier(self.NAME)))


class PostgresPassword:
    """The password of a role, changed by that role itself."""

    def __init__(self, server: Server, database: str) -> None:
        self._server = server
        self._database = database

    def change(self, current: str, new: str) -> None:
        with closing(connect(self._server, current, self._database)) as connection:
            # libpq hashes it here, so that the password itself reaches no statement log.
            connection.pgconn.change_password(self._server.user.encode(), new.encode())

    def works(self, value: str) -> bool:
        try:
            connect(self._server, value, self._database).close()
        except Refused:
            return False
        return True
