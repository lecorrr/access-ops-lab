"""A register with a mistake in it does not load, and the message says where the mistake is."""

import re
import shutil
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from accessops.company import CompanyError, load, load_runbooks

ROOT = Path(__file__).resolve().parents[2]
Edit = Callable[[str, str, str], None]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "tests/company", tmp_path / "company")
    return tmp_path / "company"


@pytest.fixture
def edit(folder: Path) -> Edit:
    def change(file: str, old: str, new: str) -> None:
        path = folder / file
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    return change


def test_both_registers_load() -> None:
    assert len(load(ROOT / "tests/company").services) == 5
    assert len(load(ROOT / "company").services) == 17


@pytest.mark.parametrize(
    ("file", "old", "new", "message"),
    [
        ("services/code.yaml", "owner:", "onwer:", r"services/code\.yaml: onwer: unknown key"),
        ("services/code.yaml", "owner: olena.vlasna", "owner: dmytro.zastupnyi", "same person"),
        ("services/code.yaml", "max_days: 14", "max_days: 0", "max_days"),
        ("services/code.yaml", "databases: [code]", "databases: [desk]", "listed twice: desk"),
        ("services/chat.yaml", "no_backup_because: ", "# ", "has a backup, or says why"),
        ("services/crm.yaml", "no_backup_because: ", "# ", "has a backup, or says why"),
        ("services/crm.yaml", 'price: "10.00"', "price: 10.00", "in quotes"),
        ("services/crm.yaml", "how_to: { open", "how_to: { opne", "how_to"),
        ("services/crm.yaml", "contract:", "contrakt:", "contrakt"),
        ("company.yaml", "Europe/Kyiv", "Europe/Kyjiv", r"company\.yaml: timezone: .*time zone"),
        ("company.yaml", "[mon,", "[monday,", "'monday' is not one of"),
        ("company.yaml", "sign_in: login", "sign_in: code", "code has no role auditor, operator"),
        ("company.yaml", "tamara.bezpechna", "serhii.bezpechnyi", "same person"),
        ("standards.yaml", "[crm:manager]", "[crm:boss]", "crm:boss, which does not exist"),
        ("standards.yaml", "[crm:manager]", "[crm:admin]", "is temporary"),
        ("standards.yaml", "[crm:manager]", "[crm]", "service:role"),
        ("credentials.yaml", "service: crm", "service: srm", "belongs to srm"),
        ("credentials.yaml", "[crm:manager]", "[crm:boss]", "known to crm:boss"),
        ("credentials.yaml", "id: chat-desk", "id: code-desk", "credential listed twice"),
        ("credentials.yaml", "  how_to: Змініть", "  # Змініть", "how_to belongs to"),
        ("controls.yaml", "every 60 min", "every hour", "'every hour' is not a timetable"),
        ("controls.yaml", "id: people", "id: access", "control listed twice: access"),
        ("policy.yaml", "critical: 15, ", "", "no answer time for: critical"),
        ("policy.yaml", "[30, 14", "[14, 30", "earliest to the latest"),
        ("watched.yaml", "host: www", "host: WWW", "host"),
    ],
)
def test_a_mistake_is_named_with_its_file(
    folder: Path, edit: Edit, file: str, old: str, new: str, message: str
) -> None:
    edit(file, old, new)
    with pytest.raises(CompanyError, match=message):
        load(folder)


def test_a_key_that_is_written_twice_is_an_error(folder: Path) -> None:
    path = folder / "services/code.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "\nowner: iryna.operator\n")
    with pytest.raises(CompanyError, match=r"code\.yaml.*owner"):
        load(folder)


def test_a_file_that_is_not_yaml_is_named(folder: Path) -> None:
    (folder / "policy.yaml").write_text("access: [")
    with pytest.raises(CompanyError, match=r"policy\.yaml"):
        load(folder)


def test_a_missing_file_is_named(folder: Path) -> None:
    (folder / "policy.yaml").unlink()
    with pytest.raises(CompanyError, match=r"policy\.yaml"):
        load(folder)


def test_a_role_that_nobody_could_approve_does_not_load(folder: Path, edit: Edit) -> None:
    # The owner of the code would be the only one left to agree to the owner's own request.
    edit("company.yaml", "security: serhii.bezpechnyi", "security: dmytro.zastupnyi")
    edit("company.yaml", "security_deputy: tamara.bezpechna", "security_deputy: olena.vlasna")
    with pytest.raises(CompanyError, match="nobody could approve code:admin for"):
        load(folder)


# --- runbooks


def runbook(folder: Path, text: str) -> None:
    (folder / "general.md").write_text(text, encoding="utf-8")


def test_a_runbook_says_who_read_it_last_and_when() -> None:
    company = load(ROOT / "tests/company")
    book = load_runbooks(company, ROOT / "tests/runbooks")["general"]
    assert (book.title, book.reread_on, book.reread_by) == (
        "Загальна інструкція", date(2026, 12, 1), "iryna.operator",
    )  # fmt: skip


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("Без заголовка\n", "the first line must be"),
        ("# Назва\n\nтекст\n", "no line 'Перечитано"),
        ("# Назва\n\nПеречитано: 2026-13-01, a.b\n", "2026-13-01 is not a date"),
    ],
)
def test_a_runbook_without_its_head_does_not_load(tmp_path: Path, text: str, message: str) -> None:
    runbook(tmp_path, text)
    with pytest.raises(CompanyError, match=message):
        load_runbooks(load(ROOT / "tests/company"), tmp_path)


HEAD = "# Назва\n\nПеречитано: 2026-12-01, a.b\n\n"


@pytest.mark.parametrize(
    "address",
    [
        "other.md", "general.md#немає-такого", "#немає-такого", "other.md#розділ",
        "../general.md", "<>", "mailto:a@dzvin.example",
    ],
)  # fmt: skip
def test_a_link_that_leads_nowhere_does_not_load(tmp_path: Path, address: str) -> None:
    runbook(tmp_path, f"{HEAD}## Розділ\n\nДив. [тут]({address}).\n")
    shown = "" if address == "<>" else address
    with pytest.raises(CompanyError, match=re.escape(f"lead nowhere: {shown} in general.md")):
        load_runbooks(load(ROOT / "tests/company"), tmp_path)


def test_a_link_may_lead_to_a_section_a_file_or_a_site(tmp_path: Path) -> None:
    runbook(
        tmp_path,
        f"{HEAD}## Хто бачить «це», і коли?\n\n[тут](#хто-бачить-це-і-коли) [там](general.md)\n"
        "[і там](general.md#хто-бачить-це-і-коли) <http://localhost:8405/targets#х>\n"
        "```bash\n# [not a link](nowhere.md)\n```\n",
    )
    assert load_runbooks(load(ROOT / "tests/company"), tmp_path).keys() == {"general"}


def test_a_service_without_its_runbook_does_not_load(tmp_path: Path) -> None:
    with pytest.raises(CompanyError, match="no runbook for general"):
        load_runbooks(load(ROOT / "tests/company"), tmp_path)
