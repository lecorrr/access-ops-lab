"""Copies of live data, the repository that keeps them, and the server where they are tried."""

import secrets
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from accessops.connectors.postgres import (
    LiveFolder,
    PostgresDumper,
    PostgresScratch,
    Server,
    connect,
)
from accessops.connectors.restic import Restic
from accessops.fakes import FakeDumper, FakeScratch, FakeVault
from accessops.files import checksums
from accessops.ports import (
    Dumper,
    NotThere,
    OutsideError,
    Refused,
    ScratchDatabase,
    SecretStore,
    Unavailable,
    Vault,
)
from tests.contracts.conftest import lab, real

COPIER = "ops/databases/backup"


@pytest.fixture(scope="session")
def repository(tmp_path_factory: pytest.TempPathFactory, worker_id: str) -> Callable[..., Restic]:
    """A repository of the tests on the lab's backup server, beside the one of the desk.

    It has a fixed name, because nobody can delete on that server and every new one would stay, and
    a key of its own, because the one of the desk changes.
    """
    working_folder = tmp_path_factory.mktemp("restic")

    def opened(**changes: str) -> Restic:
        settings = {
            "repository": f"{lab('DESK_BACKUP_REPOSITORY')}contracts-{worker_id}/",
            "password": "only random bytes are in here",
            "user": lab("DESK_BACKUP_USER"),
            "user_password": lab("DESK_BACKUP_USER_PASSWORD"),
        }
        return Restic(**(settings | changes), working_folder=working_folder)

    opened().prepare()
    return opened


@pytest.fixture(params=["fake", pytest.param("restic", marks=real)])
def vault(request: pytest.FixtureRequest, tmp_path: Path) -> Vault:
    if request.param == "fake":
        folder = tmp_path / "vault"
        folder.mkdir()
        return FakeVault(folder, lambda: datetime.now(UTC))
    kept: Vault = request.getfixturevalue("repository")()
    return kept


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "code"
    (root / "repos/team/app.git").mkdir(parents=True)
    (root / "repos/team/app.git/HEAD").write_text("ref: refs/heads/main\n")
    (root / "repos/team/app.git/файл.bin").write_bytes(secrets.token_bytes(5000))
    (root / "code.dump").write_bytes(secrets.token_bytes(20_000))
    return root


def test_what_was_stored_comes_back_byte_for_byte(
    vault: Vault, folder: Path, tmp_path: Path
) -> None:
    before = datetime.now(UTC) - timedelta(seconds=2)
    service = f"contract-{secrets.token_hex(4)}"
    stored = vault.store(folder, service)
    assert before <= stored.taken_at <= datetime.now(UTC) + timedelta(seconds=2)
    assert stored.size_bytes >= 25_000
    assert vault.snapshots(service) == [stored]
    came_back = vault.restore(stored.snapshot_id, tmp_path / "drill")
    assert checksums(came_back) == checksums(folder)


def test_each_service_has_its_own_history(vault: Vault, folder: Path) -> None:
    one, other = (f"contract-{secrets.token_hex(4)}" for _ in range(2))
    first = vault.store(folder, one)
    (folder / "code.dump").write_bytes(b"a later state")
    second = vault.store(folder, one)
    vault.store(folder, other)
    assert vault.snapshots(one) == [first, second]
    assert vault.snapshots("never-copied") == []


def test_a_snapshot_that_does_not_exist_is_said_to_be_missing(vault: Vault, tmp_path: Path) -> None:
    with pytest.raises(NotThere):
        vault.restore("deadbeef", tmp_path / "drill")


def test_a_healthy_repository_passes_its_check(vault: Vault, folder: Path) -> None:
    vault.store(folder, f"contract-{secrets.token_hex(4)}")
    vault.check()


@real
def test_not_even_the_desk_can_delete_a_copy(
    repository: Callable[..., Restic], folder: Path
) -> None:
    service = f"contract-{secrets.token_hex(4)}"
    stored = repository().store(folder, service)
    with pytest.raises(OutsideError):
        repository()._run(["forget", stored.snapshot_id])
    assert repository().snapshots(service) == [stored]


@real
def test_a_person_can_run_restic_by_hand(
    repository: Callable[..., Restic], folder: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    vault, service = repository(), f"contract-{secrets.token_hex(4)}"
    kept = vault.store(folder, service)
    assert vault.by_hand(["snapshots", "--tag", service, "--compact"]) == 0
    assert kept.snapshot_id[:8] in capfd.readouterr().out
    assert vault.by_hand(["restore", "nonsense", "--target", "/nowhere"]) == 1
    assert "no matching ID found" in capfd.readouterr().err


@real
def test_a_copy_and_a_check_at_the_same_time_wait_for_each_other(
    repository: Callable[..., Restic], folder: Path
) -> None:
    vault, service = repository(), f"contract-{secrets.token_hex(4)}"

    def three_checks() -> None:
        for _ in range(3):
            vault.check()

    with ThreadPoolExecutor() as pool:
        checks = pool.submit(three_checks)
        copies = [vault.store(folder, service) for _ in range(3)]
        checks.result()
    assert vault.snapshots(service) == copies


@real
def test_a_wrong_key_and_a_wrong_account_are_refused(repository: Callable[..., Restic]) -> None:
    with pytest.raises(Refused):
        repository(password="a guess").snapshots("code")
    with pytest.raises(OutsideError):
        repository(user_password="a guess").snapshots("code")
    # Somebody else's folder on the same server.
    elsewhere = repository(repository=lab("DESK_BACKUP_REPOSITORY").replace("/desk/", "/other/"))
    with pytest.raises(OutsideError):
        elsewhere.prepare()


# --- dumps


@dataclass(frozen=True, slots=True)
class Copies:
    dumper: Dumper
    scratch: ScratchDatabase


@pytest.fixture(params=["fake", pytest.param("postgres", marks=real)])
def copies(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Copies]:
    if request.param == "fake":
        fake = FakeDumper()
        fake.databases = {"gitea": {"public.repository": "12", "public.user": "8"}}
        fake.files = {"gitea": {"git/repositories/team/app.git/HEAD": "ref: refs/heads/main"}}
        yield Copies(fake, FakeScratch())
        return
    store: SecretStore = request.getfixturevalue("live_secrets")
    live = tmp_path / "live"
    (live / "git/repositories/team/app.git").mkdir(parents=True)
    (live / "git/repositories/team/app.git/HEAD").write_text("ref: refs/heads/main")
    (live / "data/indexers").mkdir(parents=True)
    (live / "data/indexers/huge").write_text("made anew by itself")
    folders = {"gitea": LiveFolder(live, frozenset({"data/indexers"}))}
    server = Server(lab("DESK_LIVE_DB_HOST"), 5432, "backup")
    throwaway = Server(lab("DESK_SCRATCH_DB_HOST"), 5432, "postgres")
    yield Copies(
        PostgresDumper(server, store, COPIER, folders),
        PostgresScratch(throwaway, lab("DESK_SCRATCH_DB_PASSWORD")),
    )


def test_a_restored_database_has_the_contents_of_the_moment_it_was_copied(
    copies: Copies, tmp_path: Path
) -> None:
    facts = copies.dumper.dump_database("gitea", tmp_path)
    assert "public.repository" in facts
    assert copies.scratch.restore(tmp_path / "gitea.dump") == facts


def test_files_are_copied_without_what_the_service_makes_anew(
    copies: Copies, tmp_path: Path
) -> None:
    target = tmp_path / "files"
    target.mkdir()
    facts = copies.dumper.copy_files("gitea", target)
    assert facts == checksums(target)
    assert list(facts) == ["git/repositories/team/app.git/HEAD"]


def test_a_copy_of_something_unknown_fails(copies: Copies, tmp_path: Path) -> None:
    with pytest.raises(Unavailable):
        copies.dumper.dump_database("no_such_database", tmp_path)
    with pytest.raises(NotThere):
        copies.dumper.copy_files("no-such-service", tmp_path)
    with pytest.raises(OutsideError, match=r"gitea\.dump is not in the copy"):
        copies.scratch.restore(tmp_path / "gitea.dump")


def test_a_damaged_dump_does_not_restore_and_the_next_one_does(
    copies: Copies, tmp_path: Path
) -> None:
    copies.dumper.dump_database("gitea", tmp_path)
    dump = tmp_path / "gitea.dump"
    whole = dump.read_bytes()
    dump.write_bytes(whole[: len(whole) // 2])
    with pytest.raises(OutsideError):
        copies.scratch.restore(dump)
    dump.write_bytes(whole)
    assert copies.scratch.restore(dump)


@real
@pytest.mark.parametrize(
    "statement",
    ["CREATE TABLE mine (id int)", 'DELETE FROM "user"', 'UPDATE "user" SET is_admin = true'],
)
def test_the_copier_reads_everything_and_changes_nothing(
    live_secrets: SecretStore, statement: str
) -> None:
    server = Server(lab("DESK_LIVE_DB_HOST"), 5432, "backup")
    password = live_secrets.read(COPIER).values["current"]
    with (
        closing(connect(server, password, "gitea")) as connection,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        connection.execute(statement)
