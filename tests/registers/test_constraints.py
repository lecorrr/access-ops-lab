"""Every named rule of the schema is broken once, on the real engine, and refuses by its name."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.apps import apps
from django.db import IntegrityError, connection, models

from accessops.registers.models import (
    AccessRequest,
    AccessStep,
    Approval,
    BackupState,
    ControlRun,
    Deadline,
    Envelope,
    Finding,
    Grant,
    Incident,
    IncidentNote,
    JournalEntry,
    KnownAccount,
    Notice,
    Order,
    Person,
    RestoreDrill,
    Review,
    ReviewItem,
    Rotation,
    SeatCount,
    SentReminder,
    ServiceRequest,
    StandardException,
)

pytestmark = pytest.mark.usefixtures("empty")

NOW = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)
EARLIER = NOW - timedelta(hours=1)


class Rows:
    """Valid rows of every table, so that each case changes only what it is about."""

    def __init__(self) -> None:
        self.ann = self.person("ann.first", "E1")
        self.bob = self.person("bob.second", "E2")
        self.request = AccessRequest.objects.create(**self.valid(AccessRequest))
        self.grant = Grant.objects.create(**self.valid(Grant))
        self.review = Review.objects.create(**self.valid(Review))
        self.deadline = Deadline.objects.create(**self.valid(Deadline))
        self.incident = Incident.objects.create(**self.valid(Incident))

    def person(self, login: str, employee_id: str, **changes: Any) -> Person:
        values = {
            "login": login, "employee_id": employee_id, "email": f"{login}@test.example",
            "full_name": login, "department": "ІТ", "position": "Інженер",
            "start_date": date(2026, 1, 1),
        }  # fmt: skip
        return Person.objects.create(**{**values, **changes})

    def valid(self, model: type[models.Model]) -> dict[str, Any]:
        table: dict[type[models.Model], dict[str, Any]] = {
            AccessRequest: {
                "person": self.ann, "asked_by": self.ann, "service": "code", "role": "admin",
                "days": 3, "reason": "х", "asked_at": NOW, "answer_by": LATER,
            },
            Grant: {
                "person": self.ann, "service": "code", "role": "developer", "source": "standard",
                "because": "х", "opened_at": NOW,
            },
            Review: {
                "service": "code", "period": "2026-Q4", "reviewer": self.ann, "deputy": self.bob,
                "opened_at": NOW, "due_at": LATER,
            },
            Deadline: {
                "kind": "domain", "subject": "a.example", "owner": "a", "deputy": "b",
                "ends_at": LATER, "checked_at": NOW,
            },
            Incident: {
                "fingerprint": "f1", "alert": "A", "severity": "warning", "summary": "х",
                "opened_at": NOW, "respond_by": LATER,
            },
            ServiceRequest: {
                "asked_by": self.ann, "name": "х", "what_for": "х", "data": "internal",
                "people_count": 1, "monthly_price": "1.00", "currency": "UAH", "asked_at": NOW,
                "answer_by": LATER,
            },
            StandardException: {
                "person": self.ann, "service": "code", "role": "developer", "because": "х",
                "opened_at": NOW,
            },
            KnownAccount: {
                "service": "code", "external_id": "1", "login": "ann", "active": True,
                "first_seen_at": NOW, "checked_at": NOW,
            },
            AccessStep: {
                "person": self.ann, "service": "crm", "kind": "create", "cause": "granted",
                "by_hand": True, "status": "open", "opened_at": NOW, "due_at": LATER,
            },
            Finding: {
                "kind": "not_approved", "service": "code", "subject": "ann", "detail": "х",
                "opened_at": NOW, "seen_at": NOW,
            },
            Envelope: {
                "person": self.ann, "service": "code", "sealed_at": NOW, "expires_at": LATER,
            },
            ControlRun: {"control": "backup", "slot": NOW, "started_at": NOW, "started_by": "х"},
            JournalEntry: {"at": NOW, "actor": "х", "action": "х", "subject": "х"},
            Order: {
                "kind": "back_up", "service": "code", "asked_by": "х", "asked_at": NOW,
            },
            Notice: {"to": "х", "text": "х", "created_at": NOW, "next_try_at": NOW},
            Rotation: {
                "credential": "code-desk", "reason": "too_old", "status": "running",
                "started_at": NOW, "done_by": "х",
            },
            BackupState: {
                "service": "code", "snapshot": "1", "taken_at": NOW, "checked_at": NOW,
            },
            RestoreDrill: {
                "service": "code", "started_at": NOW, "promised_minutes": 30, "done_by": "х",
            },
            SeatCount: {
                "service": "crm", "counted_at": NOW, "used": 2, "idle": 1, "monthly": "10.00",
                "saving": "0.00", "currency": "UAH",
            },
        }  # fmt: skip
        if model is Approval:
            return {
                "request": self.request, "for_person": self.ann, "voice": "owner",
                "decided_by": self.bob, "agreed": True, "decided_at": NOW,
            }  # fmt: skip
        if model is ReviewItem:
            return {"review": self.review, "grant": self.grant, "person": self.ann}
        if model is SentReminder:
            return {"deadline": self.deadline, "ends_at": LATER, "rung": 7, "sent_at": NOW}
        if model is IncidentNote:
            return {"incident": self.incident, "at": NOW, "author": "х", "text": "х"}
        return table[model]


ONCE_MORE: dict[str, Any] = {}  # the same valid row a second time

BROKEN: dict[str, tuple[type[models.Model], dict[str, Any]]] = {
    "people_full_name_filled": (Person, {"full_name": ""}),
    "people_login_well_formed": (Person, {"login": "Ann First"}),
    "people_last_day_after_start": (Person, {"last_day": date(2025, 1, 1), "closes_at": NOW}),
    "people_closing_moment_with_last_day": (Person, {"last_day": date(2026, 12, 31)}),
    "people_urgent_closing_has_a_moment": (Person, {"closed_urgently": True}),
    "access_requests_status_known": (AccessRequest, {"status": "maybe", "decided_at": NOW}),
    "access_requests_reason_filled": (AccessRequest, {"reason": "", "role": "other"}),
    "access_requests_days_positive": (AccessRequest, {"days": 0, "role": "other"}),
    "access_requests_decided_with_a_time": (AccessRequest, {"status": "approved"}),
    "access_requests_one_waiting_per_role": (AccessRequest, ONCE_MORE),
    "approvals_voice_known": (Approval, {"voice": "neighbour"}),
    "approvals_not_for_oneself": (Approval, {"decided_by": "ann"}),
    "approvals_refusal_is_explained": (Approval, {"agreed": False}),
    "approvals_one_per_voice": (Approval, ONCE_MORE),
    "approvals_two_different_people": (Approval, {"voice": "security"}),
    "service_requests_status_known": (ServiceRequest, {"status": "maybe", "decided_at": NOW}),
    "service_requests_data_known": (ServiceRequest, {"data": "secret"}),
    "service_requests_name_filled": (ServiceRequest, {"name": ""}),
    "service_requests_what_for_filled": (ServiceRequest, {"what_for": ""}),
    "service_requests_price_not_negative": (ServiceRequest, {"monthly_price": "-1.00"}),
    "service_requests_not_decided_alone": (ServiceRequest, {"decided_by": "ann"}),
    "service_requests_decided_with_a_time": (ServiceRequest, {"decided_at": NOW}),
    "service_requests_registered_with_an_id": (ServiceRequest, {"service": "board"}),
    "grants_source_known": (Grant, {"source": "favour"}),
    "grants_because_filled": (Grant, {"because": "", "role": "other"}),
    "grants_request_has_a_number": (Grant, {"source": "request"}),
    "grants_closed_with_a_reason": (Grant, {"closed_at": LATER}),
    "grants_closed_after_opening": (Grant, {"closed_at": EARLIER, "closed_because": "х"}),
    "grants_expire_after_opening": (Grant, {"expires_at": NOW, "role": "other"}),
    "grants_one_open_per_role": (Grant, ONCE_MORE),
    "standard_exceptions_because_filled": (StandardException, {"because": ""}),
    "standard_exceptions_closed_after_opening": (StandardException, {"closed_at": EARLIER}),
    "standard_exceptions_one_open": (StandardException, ONCE_MORE),
    "known_accounts_once_per_service": (KnownAccount, ONCE_MORE),
    "access_steps_kind_known": (AccessStep, {"kind": "paint"}),
    "access_steps_cause_known": (AccessStep, {"cause": "luck"}),
    "access_steps_status_known": (AccessStep, {"status": "maybe", "finished_at": NOW}),
    "access_steps_finished_with_a_time": (AccessStep, {"status": "done"}),
    "access_steps_only_people_wait": (AccessStep, {"by_hand": False}),
    "access_steps_one_open": (AccessStep, ONCE_MORE),
    "findings_kind_known": (Finding, {"kind": "odd"}),
    "findings_status_known": (Finding, {"status": "maybe"}),
    "findings_closed_with_a_time": (Finding, {"status": "closed"}),
    "findings_accepted_by_someone_until_a_date": (Finding, {"status": "accepted"}),
    "findings_one_per_subject": (Finding, ONCE_MORE),
    "envelopes_expire_after_sealing": (Envelope, {"expires_at": NOW}),
    "envelopes_opened_by_someone": (Envelope, {"opened_at": NOW}),
    "envelopes_one_unopened": (Envelope, ONCE_MORE),
    "control_runs_outcome_known": (ControlRun, {"outcome": "maybe", "finished_at": NOW}),
    "control_runs_finished_after_start": (
        ControlRun, {"outcome": "passed", "finished_at": EARLIER},
    ),
    "control_runs_finished_with_a_time": (ControlRun, {"outcome": "passed"}),
    "control_runs_one_per_slot": (ControlRun, ONCE_MORE),
    "control_runs_one_waiting": (ControlRun, {"outcome": "asked", "slot": None}),
    "journal_entries_actor_filled": (JournalEntry, {"actor": ""}),
    "journal_entries_action_filled": (JournalEntry, {"action": ""}),
    "notices_to_filled": (Notice, {"to": ""}),
    "notices_text_filled": (Notice, {"text": ""}),
    "reviews_once_a_period": (Review, ONCE_MORE),
    "reviews_period_is_a_quarter": (Review, {"period": "2026-Q5"}),
    "reviews_signed_after_opening": (
        Review, {"period": "2026-Q3", "signed_at": EARLIER, "signed_by": "х"},
    ),
    "reviews_signed_by_someone": (Review, {"period": "2026-Q3", "signed_at": NOW}),
    "review_items_decision_known": (
        ReviewItem, {"decision": "maybe", "decided_at": NOW, "decided_by": "bob"},
    ),
    "review_items_once": (ReviewItem, ONCE_MORE),
    "review_items_not_about_oneself": (
        ReviewItem, {"decision": "keep", "decided_at": NOW, "decided_by": "ann"},
    ),
    "review_items_decided_with_a_time": (ReviewItem, {"decision": "keep", "decided_by": "bob"}),
    "review_items_decided_by_someone": (ReviewItem, {"decision": "keep", "decided_at": NOW}),
    "deadlines_kind_known": (Deadline, {"kind": "mood"}),
    "deadlines_subject_filled": (Deadline, {"subject": ""}),
    "deadlines_one_per_subject": (Deadline, ONCE_MORE),
    "deadlines_unread_with_a_problem": (Deadline, {"subject": "b.example", "ends_at": None}),
    "sent_reminders_once": (SentReminder, ONCE_MORE),
    "rotations_reason_known": (Rotation, {"reason": "mood"}),
    "rotations_status_known": (Rotation, {"status": "maybe", "finished_at": NOW}),
    "rotations_finished_after_start": (Rotation, {"status": "done", "finished_at": EARLIER}),
    "rotations_finished_with_a_time": (Rotation, {"status": "done"}),
    "rotations_failure_is_explained": (Rotation, {"status": "failed", "finished_at": NOW}),
    "rotations_one_at_a_time": (Rotation, ONCE_MORE),
    "backup_states_snapshot_with_a_time": (BackupState, {"taken_at": None}),
    "backup_states_nothing_is_a_problem": (BackupState, {"snapshot": "", "taken_at": None}),
    "restore_drills_outcome_known": (RestoreDrill, {"outcome": "maybe", "finished_at": NOW}),
    "restore_drills_finished_with_a_time": (RestoreDrill, {"finished_at": NOW}),
    "restore_drills_pass_only_with_proof": (
        RestoreDrill, {"outcome": "passed", "finished_at": NOW, "compared": 0},
    ),
    "restore_drills_failure_is_explained": (
        RestoreDrill, {"outcome": "failed", "finished_at": NOW},
    ),
    "seat_counts_once_per_audit": (SeatCount, ONCE_MORE),
    "seat_counts_idle_are_among_used": (SeatCount, {"idle": 3}),
    "seat_counts_unseen_lists_promise_nothing": (SeatCount, {"used": None, "saving": "5.00"}),
    "seat_counts_amounts_not_negative": (SeatCount, {"saving": "-1.00"}),
    "orders_kind_known": (Order, {"kind": "tea"}),
    "orders_status_known": (Order, {"status": "maybe", "finished_at": LATER}),
    "orders_asked_by_filled": (Order, {"asked_by": ""}),
    "orders_finished_after_asking": (Order, {"status": "done", "finished_at": EARLIER}),
    "orders_finished_with_a_time": (Order, {"status": "done"}),
    "orders_failure_is_explained": (Order, {"status": "failed", "finished_at": LATER}),
    "orders_one_at_a_time": (Order, ONCE_MORE),
    "incidents_severity_known": (Incident, {"severity": "odd", "fingerprint": "f2"}),
    "incidents_summary_filled": (Incident, {"summary": "", "fingerprint": "f2"}),
    "incidents_taken_after_opening": (
        Incident, {"taken_at": EARLIER, "taken_by": "bob", "fingerprint": "f2"},
    ),
    "incidents_taken_by_someone": (Incident, {"taken_at": NOW, "fingerprint": "f2"}),
    "incidents_escalated_to_someone": (Incident, {"escalated_at": NOW, "fingerprint": "f2"}),
    "incidents_closed_with_an_explanation": (Incident, {"closed_at": NOW, "fingerprint": "f2"}),
    "incidents_one_open_per_alert": (Incident, ONCE_MORE),
    "incident_notes_text_filled": (IncidentNote, {"text": ""}),
}  # fmt: skip

# These need a first valid row that `Rows` does not make.
NEEDS_A_FIRST = {
    "approvals_one_per_voice", "approvals_two_different_people", "standard_exceptions_one_open",
    "known_accounts_once_per_service", "access_steps_one_open", "findings_one_per_subject",
    "envelopes_one_unopened", "control_runs_one_per_slot", "review_items_once",
    "orders_one_at_a_time", "sent_reminders_once", "rotations_one_at_a_time",
    "seat_counts_once_per_audit",
}  # fmt: skip


def test_no_rule_is_left_untested() -> None:
    named = {
        constraint.name
        for model in apps.get_app_config("registers").get_models()
        for constraint in model._meta.constraints
    }
    assert named == set(BROKEN)


@pytest.mark.parametrize("name", BROKEN)
def test_the_database_refuses(name: str) -> None:
    rows = Rows()
    model, changes = BROKEN[name]
    people = {"ann": rows.ann, "bob": rows.bob}
    changes = {
        field: people[value] if field in {"decided_by", "taken_by"} else value
        for field, value in changes.items()
    }
    if model is Person:
        with pytest.raises(IntegrityError, match=f'"{name}"'):
            rows.person(**{"login": "cat.third", "employee_id": "E3", **changes})
        return
    if name in NEEDS_A_FIRST:
        model._default_manager.create(**rows.valid(model))
    if name == "control_runs_one_waiting":
        model._default_manager.create(**{**rows.valid(model), **changes})
    with pytest.raises(IntegrityError, match=f'"{name}"'):
        model._default_manager.create(**{**rows.valid(model), **changes})


# --- the rules written in SQL


def test_an_approval_names_the_person_of_its_request() -> None:
    rows = Rows()
    other = rows.person("cat.third", "E3")
    # Otherwise a decision about one's own access could be written down as one about somebody else.
    with pytest.raises(IntegrityError, match='"approvals_person_of_the_request"'):
        Approval.objects.create(**{**rows.valid(Approval), "for_person": other})


@pytest.mark.parametrize(
    "statement",
    ["UPDATE journal_entries SET actor = 'somebody else'", "DELETE FROM journal_entries"],
)
def test_the_journal_only_grows_even_for_the_owner_of_the_table(statement: str) -> None:
    JournalEntry.objects.create(at=NOW, actor="х", action="х", subject="х")
    with (
        connection.cursor() as cursor,
        pytest.raises(IntegrityError, match="the journal only grows"),
    ):
        cursor.execute(statement)
