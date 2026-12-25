"""A start on a computer whose memory is taken."""

from pathlib import Path

import memory
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MEMINFO = """\
MemTotal:       16473840 kB
MemFree:          212340 kB
MemAvailable:   {available} kB
SwapFree:              0 kB
"""


class Docker:
    """As much of it as the script asks for: the containers that run, by project."""

    def __init__(self) -> None:
        self.containers: dict[str, tuple[str, str]] = {}
        self.asked: list[str] = []

    def answer(self, *asked: str) -> str:
        self.asked.append(asked[0])
        match asked:
            case ("ps", *_):
                rows = [f"{name}\t{project}" for name, (project, _) in self.containers.items()]
            case ("stats", "--no-stream", *_):
                rows = [f"{name}\t{used} / 15.71GiB" for name, (_, used) in self.containers.items()]
            case _:
                raise AssertionError(asked)
        return "".join(f"{row}\n" for row in rows)


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Docker:
    fake = Docker()
    monkeypatch.setattr(memory, "docker", fake.answer)
    return fake


@pytest.fixture
def meminfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "meminfo"
    monkeypatch.setattr(memory, "MEMINFO", path)
    return path


def leave(meminfo: Path, gib: float) -> None:
    meminfo.write_text(MEMINFO.format(available=int(gib * 2**20)))


def test_enough_memory_is_no_news(
    docker: Docker, meminfo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    leave(meminfo, 3)
    assert memory.main() == 0
    assert capsys.readouterr() == ("", "")
    assert not docker.asked


def test_too_little_memory_is_said_with_both_numbers(
    docker: Docker, meminfo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    leave(meminfo, 1.25)
    assert memory.main() == 1
    said = capsys.readouterr().err
    assert "needs 3.0 GiB" in said
    assert "only 1.2 GiB is available" in said
    assert "Free 1.8 GiB first" in said
    assert "make up ANYWAY=1" in said
    assert "docker compose" not in said


def test_other_projects_are_named_by_what_stops_them_the_largest_first(
    docker: Docker, meminfo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    leave(meminfo, 0.5)
    docker.containers = {
        "small-web-1": ("small", "300MiB"),
        "large-db-1": ("large", "1.5GiB"),
        "large-web-1": ("large", "512MiB"),
        "by-hand": ("", "1.2GiB"),
    }
    assert memory.main() == 1
    named = [row.split("GiB  ") for row in capsys.readouterr().err.splitlines() if "GiB  " in row]
    assert [(size.strip(), command) for size, command in named] == [
        ("2.0", "docker compose -p large stop"),
        ("1.2", "docker stop by-hand"),
        ("0.3", "docker compose -p small stop"),
    ]


def test_a_lab_that_runs_may_be_started_again(docker: Docker, meminfo: Path) -> None:
    """What it has already is a part of what it needs."""
    leave(meminfo, 1.2)
    docker.containers = {
        "access-ops-lab-keycloak-1": ("access-ops-lab", "900MiB"),
        "access-ops-lab-grafana-1": ("access-ops-lab", "1GiB"),
    }
    assert memory.main() == 0


def test_a_start_that_was_cut_off_does_not_go_on_into_a_full_memory(
    docker: Docker, meminfo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    leave(meminfo, 0.25)
    docker.containers = {"access-ops-lab-keycloak-1": ("access-ops-lab", "1.5GiB")}
    assert memory.main() == 1
    said = capsys.readouterr().err
    assert "has 1.5 GiB already" in said
    assert "only 0.2 GiB is available" in said
    assert "Free 1.3 GiB first" in said
    assert "make down" in said
    assert "docker compose -p access-ops-lab" not in said


def test_a_computer_that_is_not_linux_is_not_judged(docker: Docker, meminfo: Path) -> None:
    """Docker runs in a machine of its own there."""
    assert not meminfo.exists()
    assert memory.main() == 0


@pytest.mark.parametrize(
    ("said", "size"),
    [
        ("0B", 0),
        ("88KiB", 88 * 2**10),
        ("612.5MiB", 612.5 * 2**20),
        ("1.074GiB", 1.074 * 2**30),
        ("--", 0),  # it stopped while Docker looked
    ],
)
def test_what_docker_says_becomes_a_number(said: str, size: float) -> None:
    assert memory.in_bytes(said) == int(size)


@pytest.mark.parametrize("said", ["", "612", "612.5MB", "a lot"])
def test_what_docker_does_not_say_is_refused(said: str) -> None:
    with pytest.raises(ValueError, match="docker stats"):
        memory.in_bytes(said)


def test_the_lab_has_the_name_that_compose_gives_it() -> None:
    assert yaml.safe_load((ROOT / "compose.yaml").read_text())["name"] == memory.LAB


@pytest.mark.parametrize(
    ("path", "words"),
    [
        ("README.md", "{} GB of free memory"),
        ("README.uk.md", "{} ГБ вільної пам'яті"),
        ("Makefile", "{} GB of memory"),
    ],
)
def test_the_documents_name_the_memory_that_is_asked_for(path: str, words: str) -> None:
    assert words.format(memory.NEEDED // 2**30) in (ROOT / path).read_text()
