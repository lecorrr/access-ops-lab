from datetime import datetime
from typing import ClassVar

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models import Q

from accessops.core.logins import LOGIN
from accessops.registers.models.rules import filled, in_order, together


class Person(models.Model):
    """Someone from the HR table. Rows stay after a person leaves: the history refers to them."""

    employee_id = models.TextField(unique=True)
    login = models.TextField(unique=True)
    full_name = models.TextField(db_collation="uk-x-icu")  # sorted as the alphabet goes
    email = models.TextField(unique=True)
    department = models.TextField()
    position = models.TextField()
    manager = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="team"
    )
    start_date = models.DateField()
    last_day = models.DateField(null=True, blank=True)
    # The moment access ends. Kept beside the last day, because a dismissal can end it at once.
    closes_at = models.DateTimeField(null=True, blank=True)
    # An operator ended the access at once. The HR table, which hears of it later, cannot undo it.
    closed_urgently = models.BooleanField(default=False)

    class Meta:
        db_table = "people"
        ordering = ("full_name", "id")
        constraints = [
            filled("people", "full_name"),
            models.CheckConstraint(
                name="people_login_well_formed", condition=Q(login__regex=f"^{LOGIN.pattern}$")
            ),
            in_order("people_last_day_after_start", "start_date", "last_day"),
            together(
                "people_closing_moment_with_last_day",
                Q(last_day__isnull=True),
                Q(closes_at__isnull=True),
            ),
            models.CheckConstraint(
                name="people_urgent_closing_has_a_moment",
                condition=Q(closed_urgently=False) | Q(closes_at__isnull=False),
            ),
        ]

    def __str__(self) -> str:
        return self.full_name

    def has_left(self, now: datetime) -> bool:
        return self.closes_at is not None and self.closes_at <= now


class DeskUserManager(BaseUserManager["DeskUser"]):
    pass


class DeskUser(AbstractBaseUser):
    """A signed-in session's owner. Who they are and what they may do comes from Keycloak at
    every sign-in; nothing here is a password."""

    login = models.TextField(unique=True)
    name = models.TextField()
    groups = models.JSONField(default=list)

    USERNAME_FIELD = "login"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects = DeskUserManager()

    class Meta:
        db_table = "desk_users"

    def __str__(self) -> str:
        return self.login
