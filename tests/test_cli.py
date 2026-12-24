"""The commands, run the way a person types them."""

import io
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from accessops import __version__, runner, wiring
from accessops.cli import main
from accessops.company import Company, Runbook
from accessops.registers.models import Grant, KnownAccount, Order, Person
from tests.world import DEVELOPER, OPERATOR, World

ROOT = Path(__file__).resolve().parents[1]
CRM = "login,email,role,active,last_seen\nmariia.prodazh,m@test.example,manager,true,\n"


def test_the_version_is_printed(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit, match="0"):
        main(["--version"])
    assert capsys.readouterr().out == f"accessops {__version__}\n"


def test_check_counts_what_it_has_read(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check"]) == 0
    assert "5 services" in capsys.readouterr().out


def test_check_names_what_is_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("django.conf.settings.COMPANY_DIR", tmp_path)
    assert main(["check"]) == 1
    complaint = capsys.readouterr().err
    assert complaint.startswith("accessops: ")
    assert "company.yaml" in complaint


@pytest.mark.usefixtures("empty")
def test_migrate_refuses_a_register_that_has_lost_something_in_use(
    settled: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["migrate"]) == 0
    Grant.objects.filter(service="code", person__login=DEVELOPER).update(service="forgotten")
    assert main(["migrate"]) == 1
    assert "forgotten" in capsys.readouterr().err


def test_ask_queues_a_duty_for_the_runner(
    settled: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["ask", "backup"]) == 0
    assert capsys.readouterr().out == "asked the runner for backup\n"
    assert settled.last_run("backup").outcome == "asked"
    assert main(["ask", "nonsense"]) == 1
    assert "немає в реєстрі" in capsys.readouterr().err


@pytest.mark.parametrize("from_input", [True, False])
def test_import_users_reads_a_file_or_the_input(
    from_input: bool,
    settled: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    file = tmp_path / "crm.csv"
    file.write_text(CRM)
    monkeypatch.setattr("sys.stdin", io.StringIO(CRM))
    assert main(["import-users", "crm", "-" if from_input else str(file)]) == 0
    assert capsys.readouterr().out.startswith("crm: 1 accounts, ")
    assert KnownAccount.objects.filter(service="crm", login="mariia.prodazh").exists()


def test_a_broken_list_is_refused_with_the_line_that_is_wrong(
    settled: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(CRM.replace("true", "maybe")))
    assert main(["import-users", "crm", "-"]) == 1
    assert "рядок 2: active" in capsys.readouterr().err
    assert not KnownAccount.objects.filter(service="crm").exists()


def test_the_way_back_in_for_the_first_operator(
    settled: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An order from the server's console, and then the password itself, printed once."""
    monkeypatch.setattr(wiring, "envelopes", lambda: settled.envelopes)
    assert main(["new-password", OPERATOR]) == 0
    settled.now = datetime.now(UTC)
    order = Order.objects.get()
    assert (order.subject, order.asked_by) == (OPERATOR, "console")
    assert settled.run_orders() == 1
    capsys.readouterr()
    assert main(["hand-over", OPERATOR]) == 0
    printed = capsys.readouterr().out.strip()
    person = Person.objects.get(login=OPERATOR)
    account = settled.login.account(person.login)
    assert printed == settled.login.passwords[account.external_id]
    assert main(["hand-over", OPERATOR]) == 1
    assert "no unopened sign-in password" in capsys.readouterr().err


def test_run_starts_the_runner_with_the_real_connectors(
    settled: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[tuple[int, object]] = []

    def run(company: Company, runbooks: Mapping[str, Runbook], outside: object, port: int) -> int:
        started.append((port, outside))
        return 3

    monkeypatch.setattr(runner, "run", run)
    monkeypatch.setattr(wiring, "outside", lambda company: settled.outside)
    monkeypatch.setenv("DESK_METRICS_PORT", "9199")
    assert main(["run"]) == 3
    assert started == [(9199, settled.outside)]


def test_prepare_backups_says_when_it_is_done(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prepared: list[bool] = []
    vault = SimpleNamespace(prepare=lambda: prepared.append(True))
    monkeypatch.setattr(wiring, "restic", lambda: vault)
    assert main(["prepare-backups"]) == 0
    assert prepared == [True]
    assert capsys.readouterr().out == "the backup repository is ready\n"
