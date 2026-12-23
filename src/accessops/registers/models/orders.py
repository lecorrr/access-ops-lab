from django.db import models
from django.db.models import Q

from accessops.registers.models.rules import filled, in_order, known, together


class OrderKind(models.TextChoices):
    CLOSE_FOUND = "close_found", "закрити знайдений доступ"
    RESET_PASSWORD = "reset_password", "видати новий пароль"
    CONFIRM_CLOSURES = "confirm_closures", "закрити всі затримані записи"
    CONFIRM_LEAVERS = "confirm_leavers", "прийняти кадрову таблицю"
    ROTATE = "rotate", "змінити пароль сервісу"
    BACK_UP = "back_up", "зробити копію"
    DRILL = "drill", "пробно відновити"


class OrderStatus(models.TextChoices):
    WAITING = "waiting", "чекає"
    RUNNING = "running", "виконується"
    DONE = "done", "зроблено"
    FAILED = "failed", "не вдалося"


class Order(models.Model):
    """What an operator asked the runner to do. The pages themselves can reach no service."""

    Kind = OrderKind
    Status = OrderStatus

    kind = models.TextField(choices=Kind.choices)
    service = models.TextField(blank=True)
    subject = models.TextField(blank=True)  # a login, a finding or a credential
    asked_by = models.TextField()
    asked_at = models.DateTimeField()
    status = models.TextField(choices=Status.choices, default=Status.WAITING)
    finished_at = models.DateTimeField(null=True, blank=True)
    result = models.TextField(blank=True)

    class Meta:
        db_table = "orders"
        ordering = ("-asked_at", "-id")
        constraints = [
            known("orders", "kind", OrderKind),
            known("orders", "status", OrderStatus),
            filled("orders", "asked_by"),
            in_order("orders_finished_after_asking", "asked_at", "finished_at"),
            together(
                "orders_finished_with_a_time",
                Q(status__in=["waiting", "running"]),
                Q(finished_at__isnull=True),
            ),
            models.CheckConstraint(
                name="orders_failure_is_explained", condition=~Q(status="failed") | ~Q(result="")
            ),
            models.UniqueConstraint(
                name="orders_one_at_a_time",
                fields=["kind", "service", "subject"],
                condition=Q(status__in=["waiting", "running"]),
            ),
        ]
