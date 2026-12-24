"""Gitea's files around a restore. Every step is broken off once, and nothing may be lost."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from accessops.files import checksums
from accessops.wiring import GITEA_REBUILDS

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/gitea-files.sh"
BEFORE = {
    "git/repositories/team/app.git/HEAD": "ref: refs/heads/main",
    "data/avatars/1": "a face",
    ".gitconfig": "[user]",
    "a name with spaces/file": "x",
}
IN_THE_COPY = {"git/repositories/team/app.git/HEAD": "older", "only in the copy/file": "y"}


def fill(folder: Path, files: dict[str, str]) -> None:
    for name, contents in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(contents)


@pytest.fixture
def volume(tmp_path: Path) -> Path:
    folder = tmp_path / "volume"
    fill(folder, BEFORE)
    return folder


def run(action: str, volume: Path, breaks_at: int = 0) -> bool:
    """Whether it came to its end. `breaks_at` counts the moves: that one does not happen."""
    tools = volume.parent / "tools"
    tools.mkdir(exist_ok=True)
    count = tools / "count"
    count.write_text("0")
    move = tools / "mv"
    move.write_text(
        f"""#!/bin/sh
        n=$(($(cat {count}) + 1))
        echo $n > {count}
        [ $n != {breaks_at} ] || exit 1
        exec {shutil.which("mv")} "$@"
        """
    )
    move.chmod(0o755)
    path = f"{tools}:{os.environ['PATH']}"
    done = subprocess.run(["/bin/sh", SCRIPT, action, volume], env={"PATH": path}, check=False)  # noqa: S603
    return done.returncode == 0


def test_everything_steps_aside_and_the_copy_gets_an_empty_folder(volume: Path) -> None:
    before = checksums(volume)
    assert run("aside", volume)
    assert [one.name for one in volume.iterdir()] == ["before-restore"]
    assert checksums(volume / "before-restore") == before


@pytest.mark.parametrize("breaks_at", range(1, 6))
def test_wherever_stepping_aside_breaks_off_everything_can_be_put_back(
    breaks_at: int, volume: Path
) -> None:
    before = checksums(volume)
    assert not run("aside", volume, breaks_at)
    assert run("back", volume)
    assert checksums(volume) == before


@pytest.mark.parametrize("breaks_at", range(1, 8))
def test_wherever_putting_back_breaks_off_it_can_be_repeated(breaks_at: int, volume: Path) -> None:
    before = checksums(volume)
    assert run("aside", volume)
    fill(volume, IN_THE_COPY)
    assert not run("back", volume, breaks_at)
    assert run("back", volume)
    assert checksums(volume) == before


def test_what_was_there_is_deleted_only_when_somebody_says_so(volume: Path) -> None:
    assert run("aside", volume)
    fill(volume, IN_THE_COPY)
    restored = {name: value for name, value in checksums(volume).items() if "before" not in name}
    assert run("forget", volume)
    assert checksums(volume) == restored
    assert len(restored) == len(IN_THE_COPY)


def test_where_nothing_was_kept_nothing_changes(volume: Path) -> None:
    before = checksums(volume)
    assert run("back", volume)
    assert run("forget", volume)
    assert checksums(volume) == before
    assert not run("sideways", volume)


def test_the_nightly_copy_leaves_out_what_a_restore_has_kept() -> None:
    script = SCRIPT.read_text()
    kept = {"before-restore", "before-restore.part", "thrown-away"}
    assert all(name in script for name in kept)
    assert kept <= GITEA_REBUILDS
