"""A company of seven people on in-memory services and a real database, with a clock that the
tests move."""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from django.apps import apps
from django.db import connection, connections
from django.db.backends.utils import CursorWrapper

from accessops.company import Company, load, load_runbooks
from accessops.core.access import Account
from accessops.fakes import (
    FakeCertificates,
    FakeChat,
    FakeDomains,
    FakeDumper,
    FakeEnvelopes,
    FakeHrTable,
    FakePassword,
    FakeScratch,
    FakeSecrets,
    FakeService,
    FakeTokens,
    FakeVault,
)
from accessops.ports import CertificateFacts, HrRow, Outside
from accessops.registers.models import ControlRun, Grant, JournalEntry, Notice, Person
from accessops.usecases import accounts, grants, orders, people
from accessops.usecases.base import RUNNER, Actor
from accessops.usecases.controls import run_due
from accessops.usecases.duties import duties
from accessops.usecases.who import actor_for

HERE = Path(__file__).parent
WEDNESDAY_10_00 = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)  # 10:00 in Kyiv

OWNER = "olena.vlasna"
DEPUTY = "dmytro.zastupnyi"
SECURITY = "serhii.bezpechnyi"
SECURITY_DEPUTY = "tamara.bezpechna"
DEVELOPER = "petro.rozrobnyk"
OPERATOR = "iryna.operator"
SELLER = "mariia.prodazh"


def hr_row(number: int, name: str, department: str, position: str, manager: str = "") -> HrRow:
    return HrRow(f"E{number}", name, "", department, position, manager, date(2024, 1, 10), None)


STAFF = (
    hr_row(1, "Олена Власна", "Розробка", "Керівник розробки"),
    hr_row(2, "Дмитро Заступний", "Розробка", "Розробник", "E1"),
    hr_row(3, "Сергій Безпечний", "ІТ", "Безпека"),
    hr_row(4, "Тамара Безпечна", "ІТ", "Безпека", "E3"),
    hr_row(5, "Петро Розробник", "Розробка", "Розробник", "E1"),
    hr_row(6, "Ірина Оператор", "ІТ", "Інженер", "E3"),
    hr_row(7, "Марія Продаж", "Продажі", "Менеджер", "E1"),
)


class World:
    def __init__(self, folder: Path) -> None:
        self.company: Company = load(HERE / "company")
        self.runbooks = load_runbooks(self.company, HERE / "runbooks")
        self.now = WEDNESDAY_10_00
        self.hr = FakeHrTable(*STAFF)
        self.login = FakeService()
        self.code = FakeService(Account("robot", "desk", "desk@test.example", "admin", active=True))
        self.chat_accounts = FakeService()
        self.secrets = FakeSecrets()
        self.envelopes = FakeEnvelopes()
        self.code_password = FakePassword("code-0")
        self.chat_tokens = FakeTokens("chat-0")
        self.secrets.write("ops/services/code", {"current": "code-0"}, replaces=0)
        self.secrets.write("ops/services/chat", {"current": "chat-0"}, replaces=0)
        self.certificates = FakeCertificates(
            www_test_example=CertificateFacts(self.now + timedelta(days=60), "Test CA", "")
        )
        self.domains = FakeDomains()
        self.domains.ends["test.example"] = self.now + timedelta(days=200)
        self.dumper = FakeDumper()
        self.dumper.databases = {
            "code": {"public.repo": "12", "public.user": "8"},
            "desk": {"public.people": "7"},
        }
        self.dumper.files = {"code": {"repos/app.git/HEAD": "ref: refs/heads/main"}}
        self.scratch = FakeScratch()
        self.vault = FakeVault(folder / "vault", self.clock)
        self.chat = FakeChat()
        self.outside = Outside(
            hr=self.hr,
            services={"login": self.login, "code": self.code, "chat": self.chat_accounts},
            envelopes=self.envelopes,
            secrets=self.secrets,
            passwords={"code-desk": self.code_password},
            tokens={"chat-desk": self.chat_tokens},
            certificates=self.certificates,
            domains=self.domains,
            vault=self.vault,
            dumper=self.dumper,
            scratch=self.scratch,
            chat=self.chat,
            working_folder=folder / "work",
        )
        self._make_folders()

    def _make_folders(self) -> None:
        self.vault.folder.mkdir()
        self.outside.working_folder.mkdir()

    def copy_to(self, folder: Path) -> World:
        """The same company again, with its own fakes, its own clock and its own files."""
        shared = {id(one): one for one in (self.company, self.runbooks)}
        other = deepcopy(self, shared)
        other.vault.folder = folder / "vault"
        other.outside = replace(other.outside, working_folder=folder / "work")
        other._make_folders()
        return other

    def clock(self) -> datetime:
        return self.now

    def later(self, **by: float) -> datetime:
        self.now += timedelta(**by)
        return self.now

    def change_hr(self, employee_id: str, **changes: object) -> None:
        self.hr.people[employee_id] = replace(self.hr.people[employee_id], **changes)  # type: ignore[arg-type]  # tests name real fields

    def sync(self, confirmed: bool = False) -> people.SyncResult:
        return people.sync_people(RUNNER, self.company, self.hr.rows(), self.now, confirmed)

    def bring_up_to_date(self) -> dict[str, int]:
        return grants.bring_up_to_date(RUNNER, self.company, self.now)

    def reconcile(self, service: str, confirmed: bool = False) -> accounts.Outcome:
        return accounts.reconcile(
            RUNNER, self.company, service, self.outside.services[service], self.envelopes,
            self.now, confirmed,
        )  # fmt: skip

    def settle(self) -> None:
        """People, grants and accounts as the standards say, and nothing left to tell."""
        self.sync()
        self.bring_up_to_date()
        for service in self.outside.services:
            self.reconcile(service, confirmed=True)
        Notice.objects.all().delete()

    def run_due(self) -> int:
        table = duties(self.company, self.runbooks, self.outside, self.clock)
        return run_due(self.company, table, self.clock)

    def run_orders(self) -> int:
        return orders.carry_out(self.company, self.outside, self.clock)

    def actor(self, login: str) -> Actor:
        return actor_for(self.company, login, {"employee", "auditor", "operator"}, self.now)

    def person(self, login: str) -> Person:
        return Person.objects.get(login=login)

    def roles(self, login: str) -> set[str]:
        open_now = Grant.objects.filter(grants.open_grants(self.now), person__login=login)
        return {f"{grant.service}:{grant.role}" for grant in open_now}

    @staticmethod
    def told(to: str) -> list[str]:
        return list(Notice.objects.filter(to=to).values_list("text", flat=True))

    @staticmethod
    def journal(action: str) -> list[str]:
        entries = JournalEntry.objects.filter(action=action).order_by("id")
        return list(entries.values_list("subject", flat=True))

    @staticmethod
    def last_run(control: str) -> ControlRun:
        return ControlRun.objects.filter(control=control).order_by("-id")[0]


def forget_everything() -> None:
    """Empty the desk's tables. Inside a test's transaction this ends with the test."""
    tables = [model._meta.db_table for model in apps.get_app_config("registers").get_models()]
    with connection.cursor() as cursor:
        cursor.execute(f"TRUNCATE {', '.join(tables)} CASCADE")


@contextmanager
def another_connection() -> Iterator[CursorWrapper]:
    """A second session on the test database: another process, as far as locks can tell."""
    other = connections["default"].copy()
    try:
        with other.cursor() as cursor:
            yield cursor
    finally:
        other.close()


def logins(accounts_: Iterable[Account]) -> set[str]:
    return {account.login for account in accounts_ if account.active}
