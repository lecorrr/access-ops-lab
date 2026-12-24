"""A copy counts when it is fresh, of the usual size, and has been restored and compared."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from accessops.registers.models import BackupState, RestoreDrill
from accessops.usecases import backups
from accessops.usecases.base import DeskError, NotFound
from tests.world import OPERATOR, OWNER, World


def back_up(world: World, service: str = "code") -> None:
    backups.back_up(world.actor(OPERATOR), world.company, service, world.outside, world.now)


def drill(world: World, service: str = "code") -> RestoreDrill:
    return backups.drill(world.actor(OPERATOR), world.company, service, world.outside, world.clock)


def state(world: World, service: str = "code") -> BackupState:
    backups.check_backups(world.actor(OPERATOR), world.company, world.vault, world.now)
    return BackupState.objects.get(service=service)


def test_a_restored_copy_is_compared_table_by_table_and_file_by_file(settled: World) -> None:
    back_up(settled)
    done = drill(settled)
    assert (done.outcome, done.compared, done.differences) == ("passed", 3, [])
    assert done.snapshot == "code-1"
    assert list(settled.outside.working_folder.iterdir()) == []  # nothing stays on the disk


def test_a_table_that_did_not_survive_fails_the_drill_and_is_named(settled: World) -> None:
    back_up(settled)
    settled.scratch.loses.add("public.user")
    done = drill(settled)
    assert (done.outcome, done.detail) == ("failed", "не збіглося: 1")
    assert done.differences == [["code/public.user", "8", None]]
    assert "Пробне відновлення «Код» не вдалося" in settled.told(OWNER)[-1]


def test_a_changed_file_fails_the_drill(settled: World) -> None:
    back_up(settled)
    copy = next((settled.outside.working_folder.parent / "vault").glob("code-1"))
    (copy / "files/code/repos/app.git/HEAD").write_text("garbage")
    assert drill(settled).differences[0][0] == "code/repos/app.git/HEAD"


def test_a_drill_without_a_copy_fails_with_a_reason(settled: World) -> None:
    done = drill(settled)
    assert (done.outcome, done.detail) == ("failed", "жодної копії")


def test_an_empty_copy_proves_nothing(settled: World) -> None:
    settled.dumper.databases["desk"] = {}
    back_up(settled, "desk")
    assert drill(settled, "desk").detail == "у копії нічого не було"


def test_a_copy_without_its_list_fails_the_drill(settled: World) -> None:
    back_up(settled)
    vault = settled.outside.working_folder.parent / "vault"
    (vault / "code-1" / "manifest.json").write_text("{cut off")
    assert drill(settled).detail.startswith("у копії не те, що туди клали")


def test_the_manifest_says_what_is_inside(settled: World) -> None:
    back_up(settled)
    vault = settled.outside.working_folder.parent / "vault"
    manifest = json.loads((vault / "code-1" / "manifest.json").read_text())
    assert manifest["databases"] == {"code": {"public.repo": "12", "public.user": "8"}}
    assert list(manifest["files"]["code"]) == ["repos/app.git/HEAD"]


def test_the_check_sees_a_missing_an_old_and_a_shrunken_copy(settled: World) -> None:
    assert state(settled).problem == "жодної копії"
    back_up(settled)
    assert state(settled).problem == ""
    settled.later(hours=27)
    assert state(settled).problem == "остання копія старша за 26 год."
    settled.dumper.databases["code"] = {f"public.t{number}": "1" for number in range(200)}
    for _ in range(3):
        back_up(settled)
        settled.later(minutes=1)
    settled.dumper.databases["code"] = {"public.repo": "0"}
    back_up(settled)
    assert state(settled).problem == "остання копія значно менша за попередні"


def test_a_repository_that_does_not_verify_is_a_problem_for_every_copy(settled: World) -> None:
    back_up(settled)
    settled.vault.is_damaged = True
    assert state(settled).problem.startswith("сховище не пройшло перевірку")


def test_a_new_copy_is_known_at_once_and_not_only_after_the_daily_check(settled: World) -> None:
    assert state(settled).problem == "жодної копії"
    settled.later(minutes=5)
    back_up(settled)
    known = BackupState.objects.get(service="code")
    assert (known.taken_at, known.problem) == (settled.now, "")


def test_a_new_copy_does_not_make_an_unreadable_repository_good(settled: World) -> None:
    settled.vault.is_damaged = True
    state(settled)
    back_up(settled)
    known = BackupState.objects.get(service="code")
    assert known.taken_at == settled.now
    assert known.problem.startswith("сховище не пройшло перевірку")
    # Somebody may have repaired it, and nobody should wait until tomorrow to learn that.
    assert settled.last_run("backup-check").outcome == "asked"
    settled.vault.is_damaged = False
    settled.run_due()
    assert BackupState.objects.get(service="code").problem == ""


# --- taking a copy out, to bring a service back from it


def fetch(world: World, target: Path, which: str = "") -> backups.Fetched:
    return backups.fetch(world.company, "code", world.vault, target, which)


def test_the_newest_copy_is_fetched_unless_another_one_is_named(
    settled: World, tmp_path: Path
) -> None:
    back_up(settled)
    settled.later(hours=1)
    back_up(settled)
    target = tmp_path / "restore"
    newest = fetch(settled, target)
    assert newest.snapshot.snapshot_id == "code-2"
    assert (newest.folder / "databases/code.dump").is_file()
    assert target.stat().st_mode & 0o077 == 0  # people's data: for nobody else on the server
    (target / "left from before").touch()
    assert fetch(settled, target, "code-1").snapshot.snapshot_id == "code-1"
    assert not (target / "left from before").exists()


def test_a_copy_has_to_be_named_well_enough_to_tell_it_from_the_others(
    settled: World, tmp_path: Path
) -> None:
    with pytest.raises(NotFound, match="0 copies fit at all"):
        fetch(settled, tmp_path / "restore")
    back_up(settled)
    back_up(settled)
    with pytest.raises(NotFound, match="2 copies fit code"):
        fetch(settled, tmp_path / "restore", "code")
    with pytest.raises(NotFound, match="0 copies fit other"):
        fetch(settled, tmp_path / "restore", "other")


@pytest.mark.parametrize("lost", ["databases/code.dump", "files/code/repos/app.git/HEAD"])
def test_nothing_is_brought_back_from_a_copy_that_has_lost_something(
    lost: str, settled: World, tmp_path: Path
) -> None:
    back_up(settled)
    (settled.vault.folder / "code-1" / lost).unlink()
    with pytest.raises(DeskError, match="not what was put into the copy"):
        fetch(settled, tmp_path / "restore")


# --- whose turn it is


def test_the_drill_goes_to_the_service_that_waited_longest(settled: World) -> None:
    for service in ("code", "desk"):
        back_up(settled, service)
    assert backups.choose_drill(settled.company) == "code"
    drill(settled, "code")
    assert backups.choose_drill(settled.company) == "desk"
    settled.later(days=7)
    drill(settled, "desk")
    assert backups.choose_drill(settled.company) == "code"


def test_a_failed_drill_does_not_count_as_proof(settled: World) -> None:
    drill(settled, "code")  # there is no copy yet
    assert backups.choose_drill(settled.company) == "code"


def test_a_drill_measures_its_time(settled: World) -> None:
    back_up(settled)
    moments = iter([settled.now, settled.now + timedelta(minutes=4)])
    done = backups.drill(
        settled.actor(OPERATOR), settled.company, "code", settled.outside, lambda: next(moments)
    )
    assert done.finished_at
    assert done.finished_at - done.started_at == timedelta(minutes=4)


def test_one_copy_that_fails_does_not_keep_the_others_from_being_made(world: World) -> None:
    del world.dumper.databases["code"]
    world.run_due()
    run = world.last_run("backup")
    assert (run.outcome, run.summary) == ("failed", "скопійовано сервісів: 1, не вдалося: 1")
    assert run.evidence["failed"] == ["code: no connection to code"]
    assert set(run.evidence["snapshots"]) == {"desk"}


def test_a_service_without_a_backup_plan_says_so(settled: World) -> None:
    with pytest.raises(DeskError, match="копії не передбачено"):
        back_up(settled, "chat")
