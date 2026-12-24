from datetime import datetime

from django.db import models
from django.db.models import F, Q

from accessops.core.access import Cause, StepKind
from accessops.core.approvals import Voice
from accessops.registers.models.people import Person
from accessops.registers.models.rules import filled, in_order, known, together


class AccessRequestStatus(models.TextChoices):
    WAITING = "waiting", "чекає на рішення"
    APPROVED = "approved", "погоджено"
    REFUSED = "refused", "відмовлено"
    WITHDRAWN = "withdrawn", "відкликано"


class AccessRequest(models.Model):
    Status = AccessRequestStatus

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="requests")
    asked_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    service = models.TextField()
    role = models.TextField()
    days = models.PositiveIntegerField(null=True, blank=True)  # null: without an end date
    reason = models.TextField()
    status = models.TextField(choices=Status.choices, default=Status.WAITING)
    asked_at = models.DateTimeField()
    answer_by = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "access_requests"
        ordering = ("-asked_at", "-id")
        constraints = [
            known("access_requests", "status", AccessRequestStatus),
            filled("access_requests", "reason"),
            models.CheckConstraint(
                name="access_requests_days_positive",
                condition=Q(days__isnull=True) | Q(days__gte=1),
            ),
            together(
                "access_requests_decided_with_a_time",
                Q(status="waiting"),
                Q(decided_at__isnull=True),
            ),
            models.UniqueConstraint(
                name="access_requests_one_waiting_per_role",
                fields=["person", "service", "role"],
                condition=Q(status="waiting"),
            ),
        ]
        indexes = [
            models.Index(
                name="access_requests_waiting", fields=["answer_by"], condition=Q(status="waiting")
            ),
            models.Index(name="access_requests_asked_by", fields=["asked_by"]),
        ]

    def __str__(self) -> str:
        return f"№{self.pk} {self.person_id} {self.service}:{self.role}"


class VoiceChoices(models.TextChoices):
    OWNER = Voice.OWNER.value, "власник сервісу"
    SECURITY = Voice.SECURITY.value, "безпека"


class Approval(models.Model):
    """One voice on one request. The person is repeated here so that the database itself can
    refuse a decision about one's own access; a composite foreign key keeps the copy true."""

    request = models.ForeignKey(AccessRequest, on_delete=models.CASCADE, related_name="approvals")
    for_person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    voice = models.TextField(choices=VoiceChoices.choices)
    decided_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    agreed = models.BooleanField()
    comment = models.TextField(blank=True)
    decided_at = models.DateTimeField()

    class Meta:
        db_table = "approvals"
        ordering = ("decided_at", "id")
        constraints = [
            known("approvals", "voice", VoiceChoices),
            models.CheckConstraint(
                name="approvals_not_for_oneself", condition=~Q(decided_by=F("for_person"))
            ),
            models.CheckConstraint(
                name="approvals_refusal_is_explained", condition=Q(agreed=True) | ~Q(comment="")
            ),
            models.UniqueConstraint(name="approvals_one_per_voice", fields=["request", "voice"]),
            models.UniqueConstraint(
                name="approvals_two_different_people", fields=["request", "decided_by"]
            ),
        ]


class ServiceRequestStatus(models.TextChoices):
    WAITING = "waiting", "чекає на рішення"
    APPROVED = "approved", "погоджено, вносимо в реєстр"
    REFUSED = "refused", "відмовлено"
    REGISTERED = "registered", "у реєстрі"


class ServiceRequestData(models.TextChoices):
    PUBLIC = "public", "відкриті"
    INTERNAL = "internal", "внутрішні"
    PERSONAL = "personal", "персональні"


class ServiceRequest(models.Model):
    """A team asks for a service that is not in the register yet."""

    Status = ServiceRequestStatus

    Data = ServiceRequestData

    asked_by = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="+")
    name = models.TextField()
    what_for = models.TextField()
    instead_of = models.TextField(blank=True)  # what we already have and why it does not fit
    data = models.TextField(choices=Data.choices)
    people_count = models.PositiveIntegerField()
    monthly_price = models.DecimalField(max_digits=19, decimal_places=2)
    currency = models.TextField()
    status = models.TextField(choices=Status.choices, default=Status.WAITING)
    asked_at = models.DateTimeField()
    answer_by = models.DateTimeField()
    decided_by = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)
    service = models.TextField(blank=True)  # its id in company/services once it is registered

    class Meta:
        db_table = "service_requests"
        ordering = ("-asked_at", "-id")
        constraints = [
            known("service_requests", "status", ServiceRequestStatus),
            known("service_requests", "data", ServiceRequestData),
            filled("service_requests", "name"),
            filled("service_requests", "what_for"),
            models.CheckConstraint(
                name="service_requests_price_not_negative", condition=Q(monthly_price__gte=0)
            ),
            models.CheckConstraint(
                name="service_requests_not_decided_alone",
                condition=Q(decided_by__isnull=True) | ~Q(decided_by=F("asked_by")),
            ),
            together(
                "service_requests_decided_with_a_time",
                Q(status="waiting"),
                Q(decided_at__isnull=True),
            ),
            together(
                "service_requests_registered_with_an_id", Q(status="registered"), ~Q(service="")
            ),
        ]


class GrantSource(models.TextChoices):
    STANDARD = "standard", "стандарт"
    REQUEST = "request", "заявка"


class Grant(models.Model):
    """This person may have this role on this service, because of something, until some time."""

    Source = GrantSource

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="grants")
    service = models.TextField()
    role = models.TextField()
    source = models.TextField(choices=Source.choices)
    request = models.ForeignKey(
        AccessRequest, null=True, blank=True, on_delete=models.PROTECT, related_name="grants"
    )
    because = models.TextField()
    opened_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_because = models.TextField(blank=True)

    class Meta:
        db_table = "grants"
        ordering = ("service", "role", "-opened_at", "-id")
        constraints = [
            known("grants", "source", GrantSource),
            filled("grants", "because"),
            together("grants_request_has_a_number", Q(source="request"), Q(request__isnull=False)),
            together(
                "grants_closed_with_a_reason", Q(closed_at__isnull=True), Q(closed_because="")
            ),
            in_order("grants_closed_after_opening", "opened_at", "closed_at"),
            models.CheckConstraint(
                name="grants_expire_after_opening",
                condition=Q(expires_at__isnull=True) | Q(expires_at__gt=F("opened_at")),
            ),
            models.UniqueConstraint(
                name="grants_one_open_per_role",
                fields=["person", "service", "role", "source"],
                condition=Q(closed_at__isnull=True),
            ),
        ]
        indexes = [
            models.Index(
                name="grants_open_by_service",
                fields=["service", "person"],
                condition=Q(closed_at__isnull=True),
            ),
            # Everybody who ever held a role: they may know the passwords that it opens.
            models.Index(name="grants_by_role", fields=["service", "role"]),
            models.Index(
                name="grants_to_expire",
                fields=["expires_at"],
                condition=Q(closed_at__isnull=True, expires_at__isnull=False),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.person_id} {self.service}:{self.role}"

    def is_open(self, now: datetime) -> bool:
        return self.closed_at is None and (self.expires_at is None or self.expires_at > now)


class StandardException(models.Model):
    """The standard would give this access, and a review decided that this person does without."""

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="exceptions")
    service = models.TextField()
    role = models.TextField()
    because = models.TextField()
    opened_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "standard_exceptions"
        constraints = [
            filled("standard_exceptions", "because"),
            in_order("standard_exceptions_closed_after_opening", "opened_at", "closed_at"),
            models.UniqueConstraint(
                name="standard_exceptions_one_open",
                fields=["person", "service", "role"],
                condition=Q(closed_at__isnull=True),
            ),
        ]


class KnownAccount(models.Model):
    """An account as the last look at the service found it."""

    service = models.TextField()
    external_id = models.TextField()
    login = models.TextField()
    email = models.TextField(blank=True)
    role = models.TextField(blank=True)  # empty: none of the roles in the register
    active = models.BooleanField()
    last_seen = models.DateTimeField(null=True, blank=True)
    person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="accounts"
    )
    first_seen_at = models.DateTimeField()
    checked_at = models.DateTimeField()
    # False: an operator said so and no list exported from the service has confirmed it yet.
    confirmed = models.BooleanField(default=True)

    class Meta:
        db_table = "known_accounts"
        ordering = ("service", "login", "id")
        constraints = [
            models.UniqueConstraint(
                name="known_accounts_once_per_service", fields=["service", "external_id"]
            ),
        ]


class StepKindChoices(models.TextChoices):
    CREATE = StepKind.CREATE.value, "створити"
    ENABLE = StepKind.ENABLE.value, "увімкнути"
    SET_ROLE = StepKind.SET_ROLE.value, "змінити роль"
    DISABLE = StepKind.DISABLE.value, "закрити"


class CauseChoices(models.TextChoices):
    GRANTED = Cause.GRANTED.value, "доступ погоджено"
    GRANT_CLOSED = Cause.GRANT_CLOSED.value, "строк або підстава закінчилися"
    LEFT = Cause.LEFT.value, "людина більше не працює"
    DECIDED = Cause.DECIDED.value, "рішення за знахідкою"


class AccessStepStatus(models.TextChoices):
    OPEN = "open", "чекає"
    DONE = "done", "зроблено"
    FAILED = "failed", "не вдалося"
    DROPPED = "dropped", "більше не потрібно"


class AccessStep(models.Model):
    """A change to an account: made by the desk, or waiting for a person where there is no API."""

    Status = AccessStepStatus

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="steps")
    service = models.TextField()
    kind = models.TextField(choices=StepKindChoices.choices)
    role = models.TextField(blank=True)
    cause = models.TextField(choices=CauseChoices.choices)
    external_id = models.TextField(blank=True)
    by_hand = models.BooleanField()
    status = models.TextField(choices=Status.choices)
    opened_at = models.DateTimeField()
    due_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    finished_by = models.TextField(blank=True)
    note = models.TextField(blank=True)

    class Meta:
        db_table = "access_steps"
        ordering = ("due_at", "id")
        constraints = [
            known("access_steps", "kind", StepKindChoices),
            known("access_steps", "cause", CauseChoices),
            known("access_steps", "status", AccessStepStatus),
            together(
                "access_steps_finished_with_a_time", Q(status="open"), Q(finished_at__isnull=True)
            ),
            models.CheckConstraint(
                name="access_steps_only_people_wait", condition=~Q(status="open") | Q(by_hand=True)
            ),
            models.UniqueConstraint(
                name="access_steps_one_open",
                fields=["service", "person", "kind", "external_id"],
                condition=Q(status="open"),
            ),
        ]
        indexes = [
            models.Index(name="access_steps_open", fields=["due_at"], condition=Q(status="open")),
        ]


class FindingStatus(models.TextChoices):
    OPEN = "open", "відкрито"
    ACCEPTED = "accepted", "прийнято до дати"
    CLOSED = "closed", "закрито"


class FindingKind(models.TextChoices):
    UNKNOWN_ACCOUNT = "unknown_account", "обліковий запис невідомо чий"
    NOT_APPROVED = "not_approved", "доступ ніхто не погоджував"
    ROLE_RAISED = "role_raised", "права підняли в обхід заявки"
    SECOND_ACCOUNT = "second_account", "другий запис однієї людини"
    CLOSURES_HELD = "closures_held", "забагато закриттів за раз"
    SERVICE_FULL = "service_full", "сервіс більше нікого не приймає"
    OWNER_LEFT = "owner_left", "відповідальний більше не працює"
    POSITION_UNKNOWN = "position_unknown", "посади немає у стандартах"
    SEATS_OVER = "seats_over", "людей більше, ніж оплачених місць"
    LIST_OLD = "list_old", "давно не звіряли список користувачів"
    RUNBOOK_OLD = "runbook_old", "інструкцію давно не перечитували"
    CREDENTIAL_DUE = "credential_due", "час змінити пароль"
    REVIEW_LATE = "review_late", "перегляд доступів прострочено"


class Finding(models.Model):
    """Something a check noticed and only a person can settle."""

    Status = FindingStatus

    Kind = FindingKind

    kind = models.TextField(choices=Kind.choices)
    service = models.TextField(blank=True)
    subject = models.TextField()
    detail = models.TextField()
    person = models.ForeignKey(
        Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="findings"
    )
    status = models.TextField(choices=Status.choices, default=Status.OPEN)
    opened_at = models.DateTimeField()
    seen_at = models.DateTimeField()
    accepted_until = models.DateTimeField(null=True, blank=True)
    decided_by = models.TextField(blank=True)
    comment = models.TextField(blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "findings"
        ordering = ("-opened_at", "-id")
        constraints = [
            known("findings", "kind", FindingKind),
            known("findings", "status", FindingStatus),
            together("findings_closed_with_a_time", Q(status="closed"), Q(closed_at__isnull=False)),
            models.CheckConstraint(
                name="findings_accepted_by_someone_until_a_date",
                condition=~Q(status="accepted")
                | (Q(accepted_until__isnull=False) & ~Q(decided_by="") & ~Q(comment="")),
            ),
            models.UniqueConstraint(
                name="findings_one_per_subject",
                fields=["kind", "service", "subject"],
                condition=~Q(status="closed"),
            ),
        ]


class Envelope(models.Model):
    """A first password waiting for its owner. The password itself is in OpenBao."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="envelopes")
    service = models.TextField()
    sealed_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    opened_at = models.DateTimeField(null=True, blank=True)
    opened_by = models.TextField(blank=True)

    class Meta:
        db_table = "envelopes"
        ordering = ("-sealed_at", "-id")
        constraints = [
            models.CheckConstraint(
                name="envelopes_expire_after_sealing", condition=Q(expires_at__gt=F("sealed_at"))
            ),
            together("envelopes_opened_by_someone", Q(opened_at__isnull=True), Q(opened_by="")),
            models.UniqueConstraint(
                name="envelopes_one_unopened",
                fields=["person", "service"],
                condition=Q(opened_at__isnull=True),
            ),
        ]
