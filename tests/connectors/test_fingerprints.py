"""Two databases with the same contents have the same fingerprints, and only those."""

import os
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import psycopg
import pytest

from accessops.connectors.postgres import Server, connect, fingerprints
from accessops.ports import Refused, Unavailable

HERE = Server(
    os.environ["DESK_DB_HOST"], int(os.environ["DESK_DB_PORT"]), os.environ["DESK_DB_USER"]
)
PASSWORD = os.environ["DESK_DB_PASSWORD"]


@pytest.fixture
def connection() -> Iterator[psycopg.Connection[Any]]:
    """A session on the test server whose tables vanish with its transaction."""
    with closing(connect(HERE, PASSWORD, "postgres")) as opened:
        opened.execute("CREATE TABLE people (login text, born date, photo bytea)")
        opened.execute("CREATE TABLE empty_one (id int)")
        yield opened
        opened.rollback()


def refill(connection: psycopg.Connection[Any], *rows: tuple[str, str | None]) -> str:
    connection.execute("TRUNCATE people")
    for login, born in rows:
        connection.execute("INSERT INTO people VALUES (%s, %s, '\\x00ff')", (login, born))
    return fingerprints(connection)["public.people"]


def test_the_order_of_rows_does_not_matter_and_everything_else_does(
    connection: psycopg.Connection[Any],
) -> None:
    whole = refill(connection, ("olena", "1990-05-01"), ("petro", None))
    assert whole.startswith("2 rows, ")
    assert refill(connection, ("petro", None), ("olena", "1990-05-01")) == whole
    for changed in (
        [("olena", "1990-05-01")],
        [("olena", "1990-05-02"), ("petro", None)],
        [("olena", "1990-05-01"), ("petro", None), ("petro", None)],
        [("olena", None), ("petro", "1990-05-01")],
    ):
        assert refill(connection, *changed) != whole


def test_an_empty_table_is_counted_too(connection: psycopg.Connection[Any]) -> None:
    assert fingerprints(connection)["public.empty_one"] == "0 rows, 0"


def test_a_wrong_password_is_not_a_missing_server() -> None:
    with pytest.raises(Refused, match="the password of postgres is wrong"):
        connect(HERE, "a guess", "postgres")
    with pytest.raises(Unavailable, match="no_such at"):
        connect(HERE, PASSWORD, "no_such")
    with pytest.raises(Unavailable, match="no connection"):
        connect(Server("127.0.0.1", 1, "postgres"), PASSWORD, "postgres")
