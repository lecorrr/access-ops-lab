"""Whoever forgets the first step is told so."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def make(
    tmp_path: Path, *asked: str, docker: str = "", uv: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """With stand-ins for the two programs that everything else is started with."""
    calls = tmp_path / "calls"
    calls.touch()
    for name, answer in (("docker", docker), ("uv", uv)):
        tool = tmp_path / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> {calls}\n{answer}')
        tool.chmod(0o755)
    done = subprocess.run(  # noqa: S603 - our own Makefile
        ["/usr/bin/make", *asked], cwd=ROOT, capture_output=True, text=True, timeout=30,
        check=False, env={"PATH": f"{tmp_path}:{os.defpath}"},
    )  # fmt: skip
    return done, calls.read_text().splitlines()


@pytest.mark.parametrize("target", ["day", "load", "test-stack"])
@pytest.mark.parametrize("running", [0, 1, 2])
def test_what_needs_the_lab_says_that_it_does_not_run(
    tmp_path: Path, target: str, running: int
) -> None:
    done, calls = make(tmp_path, target, docker="echo id\n" * running)
    went_on = [one for one in calls if "tests" in one]
    if running == 2:
        assert done.returncode == 0, done.stderr
        assert went_on
    else:
        assert done.returncode != 0
        assert "make up" in done.stderr
        assert not went_on


def test_a_start_without_enough_memory_does_nothing_else(tmp_path: Path) -> None:
    done, calls = make(tmp_path, "up", uv="exit 1")
    assert done.returncode != 0
    assert calls == ["uv run stack/memory.py"]


def test_whoever_wants_to_start_it_anyway_can(tmp_path: Path) -> None:
    done, calls = make(tmp_path, "memory", "ANYWAY=1", uv="exit 1")
    assert done.returncode == 0, done.stderr
    assert not calls
