from django.db import models
from django.db.models import F, Q

from accessops.registers.models.access import Grant
from accessops.registers.models.people import Person
from accessops.registers.models.rules import in_order, known, together


class Review(models.Model):
    """Once a quarter the owner of a service goes through everyone who can use it."""

    service = models.TextField()
    period = models.TextField()  # 2026-Q4
    reviewer = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="reviews")
    deputy = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    opened_at = models.DateTimeField()
    due_at = models.DateTimeField()
    signed_at = models.DateTimeField(null=True, blank=True)
    signed_by = models.TextField(blank=True)

    class Meta:
        db_table = "reviews"
        ordering = ("-period", "service")
        constraints = [
            models.UniqueConstraint(name="reviews_once_a_period", fields=["service", "period"]),
            models.CheckConstraint(
                name="reviews_period_is_a_quarter", condition=Q(period__regex=r"^\d{4}-Q[1-4]$")
            ),
            in_order("reviews_signed_after_opening", "opened_at", "signed_at"),
            together("reviews_signed_by_someone", Q(signed_at__isnull=True), Q(signed_by="")),
        ]


class ReviewItemDecision(models.TextChoices):
    NONE = "", "ще не вирішено"
    KEEP = "keep", "лишити"
    CLOSE = "close", "закрити"


class ReviewItem(models.Model):
    Decision = ReviewItemDecision

    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="items")
    grant = models.ForeignKey(Grant, on_delete=models.PROTECT, related_name="+")
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    last_seen = models.DateTimeField(null=True, blank=True)
    decision = models.TextField(choices=Decision.choices, default=Decision.NONE, blank=True)
    decided_by = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "review_items"
        ordering = ("person__full_name", "id")
        constraints = [
            known("review_items", "decision", ReviewItemDecision),
            models.UniqueConstraint(name="review_items_once", fields=["review", "grant"]),
            models.CheckConstraint(
                name="review_items_not_about_oneself",
                condition=Q(decided_by__isnull=True) | ~Q(decided_by=F("person")),
            ),
            together(
                "review_items_decided_with_a_time", Q(decision=""), Q(decided_at__isnull=True)
            ),
            together("review_items_decided_by_someone", Q(decision=""), Q(decided_by__isnull=True)),
        ]
