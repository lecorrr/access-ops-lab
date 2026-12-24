from django.db import models
from django.db.models import Q

from accessops.core.rotation import Why
from accessops.registers.models.rules import filled, in_order, known, together


class DeadlineKind(models.TextChoices):
    SUBSCRIPTION = "subscription", "підписка"
    DOMAIN = "domain", "домен"
    CERTIFICATE = "certificate", "сертифікат"


class Deadline(models.Model):
    """Something that runs out: a subscription, a domain, a certificate."""

    Kind = DeadlineKind

    kind = models.TextField(choices=Kind.choices)
    subject = models.TextField()
    service = models.TextField(blank=True)
    owner = models.TextField()
    deputy = models.TextField()
    ends_at = models.DateTimeField(null=True, blank=True)  # null: never read successfully yet
    renews_itself = models.BooleanField(default=False)
    checked_at = models.DateTimeField()
    problem = models.TextField(blank=True)  # why the last look failed or what is wrong

    class Meta:
        db_table = "deadlines"
        ordering = ("ends_at", "id")
        constraints = [
            known("deadlines", "kind", DeadlineKind),
            filled("deadlines", "subject"),
            models.UniqueConstraint(name="deadlines_one_per_subject", fields=["kind", "subject"]),
            models.CheckConstraint(
                name="deadlines_unread_with_a_problem",
                condition=Q(ends_at__isnull=False) | ~Q(problem=""),
            ),
        ]


class SentReminder(models.Model):
    """Which reminders went out for which end date. A renewal moves the date and starts anew."""

    deadline = models.ForeignKey(Deadline, on_delete=models.CASCADE, related_name="reminders")
    ends_at = models.DateTimeField()
    rung = models.PositiveIntegerField()
    sent_at = models.DateTimeField()

    class Meta:
        db_table = "sent_reminders"
        constraints = [
            models.UniqueConstraint(
                name="sent_reminders_once", fields=["deadline", "ends_at", "rung"]
            ),
        ]


class RotationReason(models.TextChoices):
    NEVER = Why.NEVER.value, "ще ніколи не змінювали"
    AGE = Why.AGE.value, "минув строк"
    SOMEONE_LEFT = Why.SOMEONE_LEFT.value, "пішла людина, яка його знала"
    ASKED = "asked", "на прохання оператора"


class RotationStatus(models.TextChoices):
    RUNNING = "running", "триває"
    DONE = "done", "змінено"
    FAILED = "failed", "не вдалося"


class Rotation(models.Model):
    Reason = RotationReason

    Status = RotationStatus

    credential = models.TextField()
    reason = models.TextField(choices=Reason.choices)
    status = models.TextField(choices=Status.choices)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    done_by = models.TextField()
    detail = models.TextField(blank=True)

    class Meta:
        db_table = "rotations"
        ordering = ("-started_at", "-id")
        constraints = [
            known("rotations", "reason", RotationReason),
            known("rotations", "status", RotationStatus),
            in_order("rotations_finished_after_start", "started_at", "finished_at"),
            together(
                "rotations_finished_with_a_time", Q(status="running"), Q(finished_at__isnull=True)
            ),
            models.CheckConstraint(
                name="rotations_failure_is_explained", condition=~Q(status="failed") | ~Q(detail="")
            ),
            models.UniqueConstraint(
                name="rotations_one_at_a_time",
                fields=["credential"],
                condition=Q(status="running"),
            ),
        ]
        indexes = [
            models.Index(name="rotations_by_credential", fields=["credential", "-finished_at"]),
        ]


class BackupState(models.Model):
    """What the last check of a service's copies found."""

    service = models.TextField(unique=True)
    snapshot = models.TextField(blank=True)
    taken_at = models.DateTimeField(null=True, blank=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    problem = models.TextField(blank=True)
    checked_at = models.DateTimeField()

    class Meta:
        db_table = "backup_states"
        ordering = ("service",)
        constraints = [
            together("backup_states_snapshot_with_a_time", Q(snapshot=""), Q(taken_at=None)),
            models.CheckConstraint(
                name="backup_states_nothing_is_a_problem",
                condition=~Q(snapshot="") | ~Q(problem=""),
            ),
        ]


class RestoreDrillOutcome(models.TextChoices):
    RUNNING = "running", "триває"
    PASSED = "passed", "відновлено, усе збіглося"
    FAILED = "failed", "не відновлено"


class RestoreDrill(models.Model):
    Outcome = RestoreDrillOutcome

    service = models.TextField()
    snapshot = models.TextField(blank=True)
    taken_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    outcome = models.TextField(choices=Outcome.choices, default=Outcome.RUNNING)
    compared = models.PositiveIntegerField(default=0)  # tables and files
    differences = models.JSONField(default=list)
    promised_minutes = models.PositiveIntegerField()
    done_by = models.TextField()
    detail = models.TextField(blank=True)

    class Meta:
        db_table = "restore_drills"
        ordering = ("-started_at", "-id")
        constraints = [
            known("restore_drills", "outcome", RestoreDrillOutcome),
            together(
                "restore_drills_finished_with_a_time",
                Q(outcome="running"),
                Q(finished_at__isnull=True),
            ),
            # A drill that compared nothing proved nothing.
            models.CheckConstraint(
                name="restore_drills_pass_only_with_proof",
                condition=~Q(outcome="passed") | (Q(compared__gt=0) & Q(differences=[])),
            ),
            models.CheckConstraint(
                name="restore_drills_failure_is_explained",
                condition=~Q(outcome="failed") | ~Q(detail=""),
            ),
        ]
        indexes = [
            models.Index(name="restore_drills_by_service", fields=["service", "-started_at"])
        ]


class SeatCount(models.Model):
    """One service in one licence audit, in the company's currency."""

    service = models.TextField()
    counted_at = models.DateTimeField()
    bought = models.PositiveIntegerField(null=True, blank=True)  # null: one price for everybody
    used = models.PositiveIntegerField(null=True, blank=True)  # null: its user list was never seen
    idle = models.PositiveIntegerField()
    monthly = models.DecimalField(max_digits=19, decimal_places=2)
    saving = models.DecimalField(max_digits=19, decimal_places=2)
    currency = models.TextField()

    class Meta:
        db_table = "seat_counts"
        ordering = ("-counted_at", "service")
        constraints = [
            models.UniqueConstraint(
                name="seat_counts_once_per_audit", fields=["service", "counted_at"]
            ),
            models.CheckConstraint(
                name="seat_counts_idle_are_among_used", condition=Q(idle__lte=models.F("used"))
            ),
            models.CheckConstraint(
                name="seat_counts_unseen_lists_promise_nothing",
                condition=Q(used__isnull=False) | Q(idle=0, saving=0),
            ),
            models.CheckConstraint(
                name="seat_counts_amounts_not_negative",
                condition=Q(monthly__gte=0) & Q(saving__gte=0),
            ),
        ]
