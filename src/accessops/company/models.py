"""The shape of `company/*.yaml`. A key that is not listed here is an error, not a comment."""

from collections.abc import Mapping
from datetime import date, time, timedelta
from decimal import Decimal
from functools import cached_property
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PositiveInt,
    StringConstraints,
    model_validator,
)

from accessops.core import timetable
from accessops.core.access import ClosureLimit, Entitlement, Standards
from accessops.core.approvals import Deciders, RoleTerms, Voice, can_be_approved
from accessops.core.deadlines import Ladder
from accessops.core.logins import LOGIN
from accessops.core.money import Money
from accessops.core.seats import Plan
from accessops.core.triage import Severity
from accessops.core.worktime import WorkWeek

BY_HAND = "by-hand"


def _exact(value: object) -> object:
    """12.10 in YAML is a float and no longer exact, so prices are written in quotes."""
    if isinstance(value, float):
        raise ValueError("write the amount in quotes, a bare number loses precision")
    return value


def _entitlement(value: object) -> object:
    if isinstance(value, str) and value.count(":") == 1:
        return Entitlement(*value.split(":"))
    raise ValueError(f"'{value}' is not in the form service:role")


def _zone(value: object) -> object:
    try:
        return ZoneInfo(str(value))
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError(f"'{value}' is not a time zone") from error


def _weekday(value: object) -> object:
    if value not in timetable.WEEKDAYS:
        raise ValueError(f"'{value}' is not one of {', '.join(timetable.WEEKDAYS)}")
    return timetable.WEEKDAYS.index(value)


def _timetable(value: object) -> object:
    return timetable.parse(str(value))


When = Annotated[timetable.Timetable, BeforeValidator(_timetable)]


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
Login = Annotated[str, StringConstraints(pattern=f"^{LOGIN.pattern}$", max_length=63)]
Amount = Annotated[Decimal, BeforeValidator(_exact), Field(ge=0)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
Access = Annotated[Entitlement, BeforeValidator(_entitlement)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)


def _distinct(names: list[str], what: str) -> None:
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ValueError(f"{what} listed twice: {', '.join(repeated)}")


class Pair(Strict):
    """Everything the company depends on has an owner and someone who can stand in."""

    owner: Login
    deputy: Login

    @model_validator(mode="after")
    def two_people(self) -> Self:
        if self.owner == self.deputy:
            raise ValueError("the owner and the deputy are the same person")
        return self


class ServiceRole(Strict):
    id: Slug
    name: Text
    can: Text
    approval: tuple[Voice, ...] = (Voice.OWNER,)
    max_days: PositiveInt | None = None

    @property
    def terms(self) -> RoleTerms:
        return RoleTerms(self.approval, self.max_days)

    @model_validator(mode="after")
    def voices_differ(self) -> Self:
        _distinct([str(voice) for voice in self.approval], "approval")
        return self


class Robot(Strict):
    login: Text
    what_for: Text


class SeatPlan(Strict):
    price: Amount
    currency: Currency
    per: Literal["month", "year"]
    seats: PositiveInt | None = None  # absent: one price for everybody

    @cached_property
    def terms(self) -> Plan:
        months = 12 if self.per == "year" else 1
        return Plan(Money(self.price, self.currency), months, self.seats)


class Contract(Strict):
    renews_on: date
    renews_itself: bool
    paid_from: Text


class BackupPlan(Strict):
    databases: tuple[Slug, ...] = ()
    files: tuple[Slug, ...] = ()
    max_age_hours: PositiveInt
    restore_within_minutes: PositiveInt

    @property
    def max_age(self) -> timedelta:
        return timedelta(hours=self.max_age_hours)

    @model_validator(mode="after")
    def something_to_copy(self) -> Self:
        if not self.databases and not self.files:
            raise ValueError("name at least one database or folder")
        return self


class Service(Pair):
    id: Slug
    name: Text
    what_for: Text
    kind: Literal["self-hosted", "saas"]
    url: Annotated[str, StringConstraints(pattern=r"^(https?|ssh)://\S+$")]
    criticality: Literal["low", "normal", "high"]
    data: Literal["public", "internal", "personal"]
    connector: Literal["by-hand", "keycloak", "gitea", "mattermost", "grafana"]
    runbook: Slug
    roles: tuple[ServiceRole, ...] = ()  # weakest first; none when nobody has an account
    robots: tuple[Robot, ...] = ()
    how_to: Mapping[Literal["open", "close", "export"], Text] = Field(default_factory=dict)
    plan: SeatPlan | None = None
    contract: Contract | None = None
    backup: BackupPlan | None = None
    no_backup_because: Text | None = None

    @property
    def by_hand(self) -> bool:
        return self.connector == BY_HAND

    @property
    def ranked(self) -> tuple[str, ...]:
        return tuple(role.id for role in self.roles)

    def role(self, role_id: str) -> ServiceRole:
        for role in self.roles:
            if role.id == role_id:
                return role
        raise KeyError(f"{self.id} has no role '{role_id}'")

    @model_validator(mode="after")
    def complete(self) -> Self:
        _distinct([role.id for role in self.roles], "role")
        _distinct([robot.login for robot in self.robots], "robot")
        if self.kind == "saas" and (self.plan is None or self.contract is None):
            raise ValueError("a paid service names its plan and its contract")
        if (self.backup is None) == (self.no_backup_because is None):
            # Of a paid service too: "the vendor surely does it" is a guess until it is written.
            raise ValueError("a service has a backup, or says why it needs none")
        if self.by_hand and self.roles and set(self.how_to) != {"open", "close", "export"}:
            raise ValueError("work by hand needs how_to: open, close and export")
        return self


class Credential(Pair):
    id: Slug
    name: Text
    service: Slug
    kept_in: Text
    used_by: Text
    rotate_every_days: PositiveInt
    rotates: Literal["by-hand", "itself"]
    how_to: Text | None = None
    known_to: tuple[Access, ...] = ()

    @property
    def max_age(self) -> timedelta:
        return timedelta(days=self.rotate_every_days)

    @model_validator(mode="after")
    def says_how(self) -> Self:
        if (self.rotates == BY_HAND) != (self.how_to is not None):
            raise ValueError(
                "how_to belongs to credentials that are rotated by hand, and only there"
            )
        return self


class Domain(Pair):
    name: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")]


class Certificate(Pair):
    host: Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+(\.[a-z0-9-]+)*$")]
    port: Annotated[int, Field(ge=1, le=65535)] = 443


class Watched(Strict):
    domains: tuple[Domain, ...]
    certificates: tuple[Certificate, ...]

    @model_validator(mode="after")
    def once_each(self) -> Self:
        _distinct([domain.name for domain in self.domains], "domain")
        _distinct([f"{one.host}:{one.port}" for one in self.certificates], "certificate")
        return self


class Control(Strict):
    id: Slug
    name: Text
    why: Text
    when: When
    late_after_minutes: PositiveInt

    @property
    def late_after(self) -> timedelta:
        return timedelta(minutes=self.late_after_minutes)


class AccessPolicy(Strict):
    open_workdays_before_start: Annotated[int, Field(ge=0, le=10)]
    last_day_closes_at: time
    closures_per_run: ClosureLimit
    leavers_per_sync: ClosureLimit


class Reminders(Strict):
    days: tuple[int, ...]
    deputy_from: int
    everyone_from: int

    @cached_property
    def ladder(self) -> Ladder:
        return Ladder(self.days, self.deputy_from, self.everyone_from)

    @property
    def soon(self) -> timedelta:
        """Close enough to be on today's list."""
        return timedelta(days=self.deputy_from)

    @model_validator(mode="after")
    def makes_sense(self) -> Self:
        assert self.ladder  # noqa: S101 - building it runs its own checks
        return self


class Policy(Strict):
    access: AccessPolicy
    answer_requests_within_hours: PositiveInt
    first_password_lives_hours: PositiveInt
    idle_after_days: PositiveInt
    review_within_days: PositiveInt
    accept_findings_for_days: PositiveInt
    backup_may_shrink: Annotated[float, Field(gt=0, lt=1)]
    runbook_reread_after_days: PositiveInt
    user_lists_checked_within_days: PositiveInt
    reminders: Reminders
    answer_alerts_within_minutes: Mapping[Severity, PositiveInt]
    monitoring_silent_after_minutes: PositiveInt

    @property
    def alert_promises(self) -> dict[Severity, timedelta]:
        return {
            severity: timedelta(minutes=minutes)
            for severity, minutes in self.answer_alerts_within_minutes.items()
        }

    @model_validator(mode="after")
    def every_severity(self) -> Self:
        if missing := set(Severity) - set(self.answer_alerts_within_minutes):
            raise ValueError(f"no answer time for: {', '.join(sorted(missing))}")
        return self


class Hours(Strict):
    days: tuple[Annotated[int, BeforeValidator(_weekday)], ...]
    opens: time
    closes: time
    days_off: tuple[date, ...] = ()


class About(Strict):
    name: Text
    domain: Text
    timezone: Annotated[ZoneInfo, BeforeValidator(_zone)]
    working_hours: Hours
    currency: Currency
    rates: Mapping[Currency, Amount]
    sign_in: Slug  # the service whose roles `operator` and `auditor` give rights in the desk
    security: Login
    security_deputy: Login
    on_call: Login

    @cached_property
    def week(self) -> WorkWeek:
        hours = self.working_hours
        return WorkWeek(
            self.timezone, frozenset(hours.days), hours.opens, hours.closes,
            frozenset(hours.days_off),
        )  # fmt: skip

    @model_validator(mode="after")
    def makes_sense(self) -> Self:
        assert self.week  # noqa: S101 - building it runs its own checks
        if self.security == self.security_deputy:
            raise ValueError("security and its deputy are the same person")
        return self


class StandardAccess(Strict):
    """Position and department names are written exactly as in the HR table."""

    everyone: tuple[Access, ...]
    departments: Mapping[Text, tuple[Access, ...]]
    positions: Mapping[Text, tuple[Access, ...]]

    @cached_property
    def rules(self) -> Standards:
        return Standards(
            frozenset(self.everyone),
            {name: frozenset(access) for name, access in self.departments.items()},
            {name: frozenset(access) for name, access in self.positions.items()},
        )


def _services(value: tuple[Service, ...]) -> tuple[Service, ...]:
    databases = [name for one in value if one.backup for name in one.backup.databases]
    _distinct(databases, "database to back up")
    return value


class Company(Strict):
    """Everything together, with the references between the files checked."""

    about: About
    policy: Policy
    standards: StandardAccess
    services: Annotated[tuple[Service, ...], AfterValidator(_services)]
    credentials: tuple[Credential, ...]
    watched: Watched
    controls: tuple[Control, ...]

    def service(self, service_id: str) -> Service:
        return self._by_id[service_id]

    def has(self, access: Entitlement) -> bool:
        return access.service in self._by_id and access.role in self.service(access.service).ranked

    def credential(self, credential_id: str) -> Credential:
        return next(one for one in self.credentials if one.id == credential_id)

    def control(self, control_id: str) -> Control:
        return next(one for one in self.controls if one.id == control_id)

    def deciders(self, service: Service) -> Deciders:
        return Deciders(
            service.owner, service.deputy, self.about.security, self.about.security_deputy
        )

    @cached_property
    def _by_id(self) -> dict[str, Service]:
        return {service.id: service for service in self.services}

    @model_validator(mode="after")
    def references_lead_somewhere(self) -> Self:
        _distinct([one.id for one in self.credentials], "credential")
        _distinct([one.id for one in self.controls], "control")
        problems = [
            *self._bad_sign_in(),
            *self._bad_standards(),
            *self._bad_credentials(),
            *self._stuck_requests(),
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _bad_sign_in(self) -> list[str]:
        name = self.about.sign_in
        roles = set(self.service(name).ranked) if name in self._by_id else set()
        missing = sorted({"operator", "auditor"} - roles)
        return [f"sign_in: {name} has no role {', '.join(missing)}"] if missing else []

    def _bad_standards(self) -> list[str]:
        rules = self.standards.rules
        groups = [rules.everyone, *rules.departments.values(), *rules.positions.values()]
        problems = []
        for access in sorted(set().union(*groups)):
            if not self.has(access):
                problems.append(
                    f"standards name {access.service}:{access.role}, which does not exist"
                )
            elif self.service(access.service).role(access.role).max_days:
                problems.append(
                    f"{access.service}:{access.role} is temporary and cannot be a standard"
                )
        return problems

    def _bad_credentials(self) -> list[str]:
        problems = []
        for one in self.credentials:
            if one.service not in self._by_id:
                problems.append(
                    f"credential {one.id} belongs to {one.service}, which does not exist"
                )
            problems += [
                f"credential {one.id} is known to {access.service}:{access.role}, "
                "which does not exist"
                for access in one.known_to
                if not self.has(access)
            ]
        return problems

    def _stuck_requests(self) -> list[str]:
        """Every role must stay obtainable for everyone, the people who decide included."""
        problems = []
        for service in self.services:
            deciders = self.deciders(service)
            people = {deciders.owner, deciders.deputy, deciders.security, deciders.security_deputy}
            problems += [
                f"nobody could approve {service.id}:{role.id} for {login}"
                for role in service.roles
                for login in sorted(people)
                if not can_be_approved(role.approval, deciders, {login})
            ]
        return problems
