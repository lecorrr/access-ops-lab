"""Changes to tables that are already in use."""

import pytest
from django.core.management import call_command
from django.db import connection


def answer_to(question: str, *values: str) -> object:
    with connection.cursor() as cursor:
        cursor.execute(question, values)
        row = cursor.fetchone()
    return row[0] if row else None


@pytest.mark.django_db(transaction=True)
def test_an_index_whose_build_was_cut_short_is_built_again() -> None:
    """Indexes are built beside a working desk, and what a broken build leaves is in the way."""
    try:
        call_command("migrate", "registers", "0006", verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("CREATE INDEX journal_entries_by_actor ON journal_entries (actor)")
    finally:
        call_command("migrate", "registers", verbosity=0)
    built = answer_to("SELECT indexdef FROM pg_indexes WHERE indexname='journal_entries_by_actor'")
    assert "(actor, at DESC)" in str(built)
    # The build may take as long as it needs, and what comes after it may not.
    patience = "SELECT setting = reset_val AND setting <> '0' FROM pg_settings WHERE name = %s"
    assert answer_to(patience, "statement_timeout")
