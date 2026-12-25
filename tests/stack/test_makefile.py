"""Whoever forgets the first step is told so."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("target", ["day", "load", "test-stack"])
@pytest.mark.parametrize("running", [0, 1, 2])
def test_what_needs_the_lab_says_that_it_does_not_run(
    tmp_path: Path, target: str, running: int
) -> None:
    """With stand-ins for the two programs that everything else is started with."""
    asked = tmp_path / "asked"
    for name, answer in (("docker", "echo id\n" * running), ("uv", "")):
        tool = tmp_path / name
        tool.write_text(f'#!/bin/sh\necho "{name} $*" >> {asked}\n{answer}')
        tool.chmod(0o755)
    done = subprocess.run(  # noqa: S603 - our own Makefile
        ["/usr/bin/make", target], cwd=ROOT, capture_output=True, text=True, timeout=30,
        check=False, env={"PATH": f"{tmp_path}:{os.defpath}"},
    )  # fmt: skip
    went_on = [one for one in asked.read_text().splitlines() if "tests" in one]
    if running == 2:
        assert done.returncode == 0, done.stderr
        assert went_on
    else:
        assert done.returncode != 0
        assert "make up" in done.stderr
        assert not went_on
