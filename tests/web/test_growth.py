"""What stays quick when the tables have been growing for years.

Time depends on the machine. How many rows PostgreSQL goes through for an answer does not.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accessops.registers.models import ControlRun, Grant, JournalEntry
from accessops.usecases import controls, credentials
from accessops.web.shown import PAGE
from tests.web.conftest import Visit
from tests.world import DEVELOPER, OPERATOR, World

ROWS = 4000


def _went_through(plan: dict[str, Any]) -> int:
    rows = 0
    if "Relation Name" in plan:
        skipped = plan.get("Rows Removed by Filter", 0) + plan.get(
            "Rows Removed by Index Recheck", 0
        )
        rows = round((plan["Actual Rows"] + skipped) * plan["Actual Loops"])
    return rows + sum(_went_through(one) for one in plan.get("Plans", ()))


def rows_read(ask: Callable[[], object]) -> int:
    with CaptureQueriesContext(connection) as asked:
        ask()
    rows = 0
    with connection.cursor() as cursor:
        for query in asked.captured_queries:
            assert query["sql"].startswith(("SELECT", "(")), "looking changes nothing"
            cursor.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {query['sql']}")
            answer = cursor.fetchone()
            assert answer is not None
            rows += _went_through(answer[0][0]["Plan"])
    return rows


def count_up(table: str) -> None:
    """The planner knows a table by its statistics."""
    with connection.cursor() as cursor:
        cursor.execute(f"ANALYZE {table}")


@pytest.fixture
def long_journal(settled: World) -> World:
    JournalEntry.objects.bulk_create(
        JournalEntry(
            at=settled.now - timedelta(minutes=number),
            actor=f"somebody{number % 50}",
            action="person.changed" if number % 7 else "person.joined",
            subject=f"other{number % 90}",
            detail={},
        )
        for number in range(ROWS)
    )
    count_up("journal_entries")
    return settled


def test_a_deep_page_of_the_journal_is_as_near_as_the_first(
    long_journal: World, visit: Visit
) -> None:
    client, address = visit(OPERATOR), reverse("journal")
    middle = JournalEntry.objects.order_by("at", "pk")[ROWS // 2].pk
    first = rows_read(lambda: client.get(address))
    assert first < 3 * PAGE
    assert rows_read(lambda: client.get(address, {"after": middle})) <= first + PAGE


@pytest.mark.parametrize("words", ["nobody", "somebody7", "other8", "person.joined"])
def test_the_journal_is_searched_without_reading_it(
    long_journal: World, visit: Visit, words: str
) -> None:
    client, address = visit(OPERATOR), reverse("journal")
    assert rows_read(lambda: client.get(address, {"q": words})) < 6 * PAGE


def test_the_last_run_of_every_duty_is_found_without_the_runs_before_it(settled: World) -> None:
    for duty in settled.company.controls[:2]:
        ControlRun.objects.bulk_create(
            ControlRun(
                control=duty.id,
                slot=settled.now - timedelta(minutes=5 * number),
                started_by="runner",
                started_at=settled.now - timedelta(minutes=5 * number),
                finished_at=settled.now - timedelta(minutes=5 * number - 1),
                outcome="passed",
                evidence={"seen": list(range(50))},
            )
            for number in range(1, ROWS // 2)
        )
    count_up("control_runs")
    standings = controls.standings(settled.company, settled.now)
    assert {one.last.slot for one in standings if one.last} == {settled.now - timedelta(minutes=5)}
    duties = len(settled.company.controls)
    assert rows_read(lambda: controls.standings(settled.company, settled.now)) <= 2 * duties


def test_who_knew_a_password_is_found_without_everybody_who_knew_another(settled: World) -> None:
    before = rows_read(lambda: credentials.states(settled.company, settled.now))
    Grant.objects.bulk_create(
        Grant(
            person=settled.person(DEVELOPER),
            service="chat",
            role="member",
            source="standard",
            because="усі",
            opened_at=settled.now - timedelta(days=2),
            closed_at=settled.now - timedelta(days=1),
            closed_because="давно",
        )
        for _ in range(ROWS)
    )
    count_up("grants")
    assert rows_read(lambda: credentials.states(settled.company, settled.now)) <= before + PAGE
