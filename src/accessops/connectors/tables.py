"""CSV files that people export: the HR table, and the user lists of services without an API.

What is wrong with a file is said in Ukrainian: whoever exported it reads that on a page.
"""

import csv
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime
from pathlib import Path

from accessops.core.access import Account
from accessops.ports import HrRow, OutsideError

HR_COLUMNS = (
    "employee_id", "full_name", "email", "department", "position", "manager_id", "start_date",
    "last_day",
)  # fmt: skip
USER_COLUMNS = ("login", "email", "role", "active", "last_seen")
YES_NO = {"true": True, "false": False}
LONGEST = 5_000_000  # characters; a list of people is much shorter


class BadTable(OutsideError):
    """The file is not what it should be. The message names the line, not its contents."""


def _rows(name: str, text: str, columns: Sequence[str]) -> Iterator[tuple[int, dict[str, str]]]:
    if len(text) > LONGEST:
        raise BadTable(f"{name}: завеликий файл")
    reader = csv.DictReader(text.removeprefix("\ufeff").splitlines(), strict=True)
    if sorted(reader.fieldnames or ()) != sorted(columns):
        raise BadTable(f"{name}: потрібні такі колонки: {', '.join(columns)}")
    try:
        for row in reader:
            if None in row or None in row.values():
                raise BadTable(f"{name}, рядок {reader.line_num}: інша кількість колонок")
            yield reader.line_num, {key: value.strip() for key, value in row.items()}
    except csv.Error as error:
        # The reader has counted only the lines that it understood.
        raise BadTable(f"{name}, рядок {reader.line_num + 1}: {error}") from error


def _day(name: str, line: int, column: str, value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise BadTable(f"{name}, рядок {line}: {column} не дата, як-от 2026-12-31") from error


def parse_people(name: str, text: str) -> list[HrRow]:
    people: dict[str, HrRow] = {}
    for line, row in _rows(name, text, HR_COLUMNS):
        for column in ("employee_id", "full_name", "department", "position", "start_date"):
            if not row[column]:
                raise BadTable(f"{name}, рядок {line}: немає {column}")
        if row["employee_id"] in people:
            raise BadTable(f"{name}, рядок {line}: такий employee_id вже є")
        start = _day(name, line, "start_date", row["start_date"])
        last = _day(name, line, "last_day", row["last_day"]) if row["last_day"] else None
        if last is not None and last < start:
            raise BadTable(f"{name}, рядок {line}: last_day раніше за start_date")
        people[row["employee_id"]] = HrRow(
            employee_id=row["employee_id"],
            full_name=row["full_name"],
            email=row["email"],
            department=row["department"],
            position=row["position"],
            manager_id=row["manager_id"],
            start_date=start,
            last_day=last,
        )
    return list(people.values())


class HrFile:
    """The HR table as a file that the HR system or a person exports."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def rows(self) -> list[HrRow]:
        try:
            text = self._path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise OutsideError(f"{self._path.name} cannot be read") from error
        return parse_people(self._path.name, text)


def parse_users(name: str, text: str) -> list[Account]:
    """A user list exported from a service. The id of an account here is its login."""
    accounts: dict[str, Account] = {}
    for line, row in _rows(name, text, USER_COLUMNS):
        login = row["login"]
        if not login:
            raise BadTable(f"{name}, рядок {line}: немає login")
        if login in accounts:
            raise BadTable(f"{name}, рядок {line}: такий login вже є")
        if row["active"].lower() not in YES_NO:
            raise BadTable(f"{name}, рядок {line}: active має бути true або false")
        seen = _day(name, line, "last_seen", row["last_seen"]) if row["last_seen"] else None
        accounts[login] = Account(
            external_id=login,
            login=login,
            email=row["email"],
            role=row["role"] or None,
            active=YES_NO[row["active"].lower()],
            last_seen=datetime(seen.year, seen.month, seen.day, tzinfo=UTC) if seen else None,
        )
    return list(accounts.values())
