from django.db import models
from django.db.models import Q

from accessops.registers.models.rules import filled, in_order, known, together


class ControlRunOutcome(models.TextChoices):
    ASKED = "asked", "чекає на виконавця"
    RUNNING = "running", "триває"
    PASSED = "passed", "усе гаразд"
    ATTENTION = "attention", "потрібна людина"
    FAILED = "failed", "не вдалося перевірити"


class ControlRun(models.Model):
    """The evidence of one run of a regular duty."""

    Outcome = ControlRunOutcome

    control = models.TextField()
    slot = models.DateTimeField(null=True, blank=True)  # null: somebody asked for it
    started_at = models.DateTimeField()  # for a run that waits, when it was asked for
    finished_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField(choices=Outcome.choices, default=Outcome.RUNNING)
    summary = models.TextField(blank=True)
    evidence = models.JSONField(default=dict)
    started_by = models.TextField()
    attempts = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "control_runs"
        ordering = ("-started_at", "-id")
        constraints = [
            known("control_runs", "outcome", ControlRunOutcome),
            in_order("control_runs_finished_after_start", "started_at", "finished_at"),
            together(
                "control_runs_finished_with_a_time",
                Q(outcome__in=["asked", "running"]),
                Q(finished_at__isnull=True),
            ),
            models.UniqueConstraint(
                name="control_runs_one_per_slot",
                fields=["control", "slot"],
                condition=Q(slot__isnull=False),
            ),
            models.UniqueConstraint(
                name="control_runs_one_waiting",
                fields=["control"],
                condition=Q(outcome="asked"),
            ),
        ]
        indexes = [models.Index(name="control_runs_by_control", fields=["control", "-started_at"])]


class JournalEntry(models.Model):
    """Who did what. Rows are only added: a trigger and the database role see to that."""

    at = models.DateTimeField()
    actor = models.TextField()
    action = models.TextField()
    subject = models.TextField()
    detail = models.JSONField(default=dict)

    class Meta:
        db_table = "journal_entries"
        ordering = ("-at", "-id")
        constraints = [filled("journal_entries", "actor"), filled("journal_entries", "action")]
        indexes = [
            models.Index(name="journal_entries_by_time", fields=["-at", "-id"]),
            models.Index(name="journal_entries_by_subject", fields=["subject", "-at"]),
            models.Index(name="journal_entries_by_actor", fields=["actor", "-at"]),
            models.Index(name="journal_entries_by_action", fields=["action", "-at"]),
        ]


class Notice(models.Model):
    """A message to be sent. It is written in the same transaction as the thing it is about."""

    to = models.TextField()  # a login, or #channel
    text = models.TextField()
    created_at = models.DateTimeField()
    sent_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    next_try_at = models.DateTimeField()
    problem = models.TextField(blank=True)
    # Something is broken now. It does not queue behind the greetings to a hundred newcomers.
    urgent = models.BooleanField(default=False, db_default=False)

    class Meta:
        db_table = "notices"
        ordering = ("created_at", "id")
        constraints = [filled("notices", "to"), filled("notices", "text")]
        indexes = [
            models.Index(
                name="notices_to_send", fields=["next_try_at"], condition=Q(sent_at__isnull=True)
            ),
        ]
