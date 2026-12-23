"""Rules that Django cannot express, written in SQL."""

from django.db import migrations

# The journal only grows. The trigger holds for every role, the owner included; the application's
# role does not even have the privilege.
JOURNAL = """
CREATE FUNCTION journal_only_grows() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'the journal only grows' USING ERRCODE = 'restrict_violation';
END $$;

CREATE TRIGGER journal_entries_only_grow
    BEFORE UPDATE OR DELETE ON journal_entries
    FOR EACH STATEMENT EXECUTE FUNCTION journal_only_grows();

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'accessops_app') THEN
        REVOKE UPDATE, DELETE, TRUNCATE ON journal_entries FROM accessops_app;
    END IF;
END $$;
"""

JOURNAL_BACK = """
DROP TRIGGER journal_entries_only_grow ON journal_entries;
DROP FUNCTION journal_only_grows();
"""

# approvals.for_person_id repeats access_requests.person_id, so that a CHECK can compare it with
# the person who decides. This keeps the copy equal to the original.
SAME_PERSON = """
ALTER TABLE access_requests
    ADD CONSTRAINT access_requests_id_and_person UNIQUE (id, person_id);
ALTER TABLE approvals
    ADD CONSTRAINT approvals_person_of_the_request
    FOREIGN KEY (request_id, for_person_id) REFERENCES access_requests (id, person_id)
    ON DELETE CASCADE;
"""

SAME_PERSON_BACK = """
ALTER TABLE approvals DROP CONSTRAINT approvals_person_of_the_request;
ALTER TABLE access_requests DROP CONSTRAINT access_requests_id_and_person;
"""


class Migration(migrations.Migration):
    dependencies = [("registers", "0001_initial")]

    operations = [
        migrations.RunSQL(JOURNAL, JOURNAL_BACK),
        migrations.RunSQL(SAME_PERSON, SAME_PERSON_BACK),
    ]
