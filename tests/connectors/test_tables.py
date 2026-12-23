"""CSV files come from people and from other programs, so everything can be wrong in them."""

import csv
import io
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from accessops.connectors.tables import BadTable, HrFile, parse_people, parse_users
from accessops.core.access import Account
from accessops.ports import HrRow, OutsideError

PEOPLE = "employee_id,full_name,email,department,position,manager_id,start_date,last_day\n"
USERS = "login,email,role,active,last_seen\n"
GOOD = "E1,Олена Власна,olena@dzvin.example,Розробка,Розробник,,2024-01-10,\n"


def test_a_table_of_people_is_read_with_or_without_the_mark_that_excel_adds() -> None:
    row = HrRow(
        "E1", "Олена Власна", "olena@dzvin.example", "Розробка", "Розробник", "",
        date(2024, 1, 10), None,
    )  # fmt: skip
    assert parse_people("people.csv", PEOPLE + GOOD) == [row]
    assert parse_people("people.csv", "\ufeff" + PEOPLE + GOOD.replace("\n", "\r\n")) == [row]


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("", "people.csv: the columns must be employee_id"),
        (PEOPLE.replace("email", "mail"), "people.csv: the columns must be"),
        (PEOPLE + GOOD.replace("E1", ""), "people.csv, line 2: employee_id is empty"),
        (PEOPLE + GOOD.replace("Розробник", " "), "people.csv, line 2: position is empty"),
        (PEOPLE + GOOD + GOOD, "people.csv, line 3: this employee_id is already in the table"),
        (PEOPLE + GOOD.replace("2024-01-10", "10.01.2024"), "line 2: start_date is not a date"),
        (PEOPLE + GOOD.replace(",\n", ",2024-02-30\n"), "line 2: last_day is not a date"),
        (PEOPLE + GOOD.replace(",\n", ",2024-01-09\n"), "line 2: last_day is before start_date"),
        (PEOPLE + GOOD.replace(",\n", ",,extra\n"), "line 2: another number of columns"),
        (PEOPLE + "E1,short\n", "line 2: another number of columns"),
        (PEOPLE + 'E1,"Олена"oops,,,,,,\n', "people.csv, line 2: "),
        ("x" * 5_000_001, "people.csv: too large"),
    ],
)
def test_a_broken_table_names_the_line_and_not_the_person(text: str, problem: str) -> None:
    with pytest.raises(BadTable, match=problem) as caught:
        parse_people("people.csv", text)
    assert "Олена" not in str(caught.value)


def test_the_file_may_be_missing_or_in_another_encoding(tmp_path: Path) -> None:
    path = tmp_path / "people.csv"
    with pytest.raises(OutsideError, match=r"people\.csv cannot be read"):
        HrFile(path).rows()
    path.write_bytes((PEOPLE + GOOD).encode("cp1251"))
    with pytest.raises(OutsideError, match=r"people\.csv cannot be read"):
        HrFile(path).rows()
    path.write_text(PEOPLE + GOOD, encoding="utf-8")
    assert [row.employee_id for row in HrFile(path).rows()] == ["E1"]


def test_a_user_list_becomes_accounts_whose_id_is_the_login() -> None:
    text = USERS + "olena,o@dzvin.example,manager,TRUE,2026-12-01\nold,,,false,\n"
    assert parse_users("crm.csv", text) == [
        Account("olena", "olena", "o@dzvin.example", "manager", active=True,
                last_seen=datetime(2026, 12, 1, tzinfo=UTC)),
        Account("old", "old", "", None, active=False, last_seen=None),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("row", "problem"),
    [
        (",a@b.example,manager,true,", "crm.csv, line 2: login is empty"),
        ("olena,a@b.example,manager,yes,", "crm.csv, line 2: active must be true or false"),
        ("olena,a@b.example,manager,true,yesterday", "line 2: last_seen is not a date"),
        ("olena,,,true,\nolena,,,true,", "line 3: this login is already in the list"),
    ],
)
def test_a_broken_user_list_is_refused(row: str, problem: str) -> None:
    with pytest.raises(BadTable, match=problem):
        parse_users("crm.csv", USERS + row)


words = st.text(st.characters(exclude_categories=("C", "Z")), min_size=1, max_size=12)
days = st.dates(date(2000, 1, 1), date(2040, 1, 1))


@given(st.lists(st.tuples(words, words, words, days), unique_by=lambda one: one[0], max_size=8))
def test_whatever_was_exported_is_read_back(rows: list[tuple[str, str, str, date]]) -> None:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(PEOPLE.strip().split(","))
    for employee_id, name, department, start in rows:
        writer.writerow([employee_id, name, "", department, "посада", "", start.isoformat(), ""])
    read = parse_people("people.csv", out.getvalue())
    assert [
        (one.employee_id, one.full_name, one.department, one.start_date) for one in read
    ] == rows
