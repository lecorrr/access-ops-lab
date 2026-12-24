from django.db import models
from django.db.models import Q

from accessops.core.triage import Severity
from accessops.registers.models.people import Person
from accessops.registers.models.rules import filled, in_order, known, together


class IncidentLevel(models.TextChoices):
    CRITICAL = Severity.CRITICAL.value, "критичний"
    WARNING = Severity.WARNING.value, "попередження"
    INFO = Severity.INFO.value, "до відома"


class Incident(models.Model):
    Level = IncidentLevel

    fingerprint = models.TextField()
    alert = models.TextField()
    service = models.TextField(blank=True)
    severity = models.TextField(choices=Level.choices)
    summary = models.TextField()
    first_step = models.TextField(blank=True)
    runbook = models.TextField(blank=True)
    opened_at = models.DateTimeField()
    respond_by = models.DateTimeField()
    taken_at = models.DateTimeField(null=True, blank=True)
    taken_by = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    escalated_at = models.DateTimeField(null=True, blank=True)
    escalated_to = models.TextField(blank=True)
    calmed_at = models.DateTimeField(null=True, blank=True)  # the alert stopped by itself
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.TextField(blank=True)
    what_it_was = models.TextField(blank=True)

    class Meta:
        db_table = "incidents"
        ordering = ("-opened_at", "-id")
        constraints = [
            known("incidents", "severity", IncidentLevel),
            filled("incidents", "summary"),
            in_order("incidents_taken_after_opening", "opened_at", "taken_at"),
            together(
                "incidents_taken_by_someone", Q(taken_at__isnull=True), Q(taken_by__isnull=True)
            ),
            together(
                "incidents_escalated_to_someone", Q(escalated_at__isnull=True), Q(escalated_to="")
            ),
            together(
                "incidents_closed_with_an_explanation",
                Q(closed_at__isnull=True),
                Q(what_it_was=""),
            ),
            models.UniqueConstraint(
                name="incidents_one_open_per_alert",
                fields=["fingerprint"],
                condition=Q(closed_at__isnull=True),
            ),
        ]
        indexes = [
            models.Index(
                name="incidents_open", fields=["respond_by"], condition=Q(closed_at__isnull=True)
            ),
        ]


class IncidentNote(models.Model):
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="notes")
    at = models.DateTimeField()
    author = models.TextField()
    text = models.TextField()

    class Meta:
        db_table = "incident_notes"
        ordering = ("at", "id")
        constraints = [filled("incident_notes", "text")]


class Beat(models.Model):
    """When something that speaks up regularly was last heard, or when we began to listen."""

    name = models.TextField(primary_key=True)
    heard_at = models.DateTimeField()

    class Meta:
        db_table = "beats"
