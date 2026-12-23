"""Shorthand for constraints that many tables share."""

from django.db import models
from django.db.models import F, Q


def known(table: str, field: str, choices: type[models.TextChoices]) -> models.CheckConstraint:
    """A closed set of values. A migration can add one and, unlike a native enum, remove one."""
    return models.CheckConstraint(
        name=f"{table}_{field}_known", condition=Q(**{f"{field}__in": choices.values})
    )


def filled(table: str, field: str) -> models.CheckConstraint:
    return models.CheckConstraint(name=f"{table}_{field}_filled", condition=~Q(**{field: ""}))


def together(name: str, one: Q, other: Q) -> models.CheckConstraint:
    """Both conditions hold, or neither does."""
    return models.CheckConstraint(name=name, condition=(one & other) | (~one & ~other))


def in_order(name: str, earlier: str, later: str) -> models.CheckConstraint:
    """`later` is not before `earlier`; a missing value has nothing to compare."""
    return models.CheckConstraint(
        name=name, condition=Q(**{f"{later}__isnull": True}) | Q(**{f"{later}__gte": F(earlier)})
    )
