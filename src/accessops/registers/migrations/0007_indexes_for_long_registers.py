"""Indexes for tables that have been growing for years.

They are built while the desk works, so this migration has no transaction around it. A build that
was cut short leaves an index which PostgreSQL does not use, and a second attempt starts by
dropping it.
"""

from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models

INDEXES = {
    "journalentry": [
        models.Index(fields=["actor", "-at"], name="journal_entries_by_actor"),
        models.Index(fields=["action", "-at"], name="journal_entries_by_action"),
    ],
    "grant": [models.Index(fields=["service", "role"], name="grants_by_role")],
}


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("registers", "0006_room_and_urgency")]

    operations = [
        # The desk gives up on a query after 15 seconds, and a long journal needs more than that.
        migrations.RunSQL("SET statement_timeout = 0", "SET statement_timeout = 0"),
        *(
            operation
            for model, indexes in INDEXES.items()
            for index in indexes
            for operation in (
                migrations.RunSQL(
                    f"DROP INDEX CONCURRENTLY IF EXISTS {index.name}", migrations.RunSQL.noop
                ),
                AddIndexConcurrently(model, index),
            )
        ),
        migrations.RunSQL("RESET statement_timeout", "RESET statement_timeout"),
    ]
