"""Networks whose addresses have changed under a lab that runs."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import networks
import new_secrets
import pytest

ROOT = Path(__file__).resolve().parents[2]
WANTED = {"lab_pages": "10.0.0.0/27", "lab_watch": "10.0.0.32/27"}


class Docker:
    """As much of it as the script asks for, and a list of what it was asked to change."""

    def __init__(self) -> None:
        self.networks = {"bridge": "172.17.0.0/16", **WANTED}
        self.stopped = 0

    def answer(self, *asked: str) -> str:
        match asked:
            case ("compose", "config", *_):
                given = {
                    name.removeprefix("lab_"): {
                        "name": name, "ipam": {"config": [{"subnet": addresses}]},
                    }
                    for name, addresses in WANTED.items()
                }  # fmt: skip
                return json.dumps({"networks": given})
            case ("network", "ls", *_):
                return "\n".join(self.networks) + "\n"
            case ("network", "inspect", *names):
                has = {name: [{"Subnet": self.networks[name]}] for name in names}
                return json.dumps(
                    [{"Name": name, "IPAM": {"Config": one}} for name, one in has.items()]
                )
        raise AssertionError(asked)

    def stop(self) -> None:
        self.stopped += 1


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Docker:
    fake = Docker()
    monkeypatch.setattr(networks, "docker", fake.answer)
    monkeypatch.setattr(networks, "stop_everything", fake.stop)
    return fake


@pytest.mark.parametrize("arguments", [[], ["--renew"]])
@pytest.mark.parametrize("there", [set(), {"lab_pages"}, set(WANTED)])
def test_networks_that_are_right_or_not_there_yet_are_left_alone(
    docker: Docker, arguments: list[str], there: set[str]
) -> None:
    for name in WANTED.keys() - there:
        del docker.networks[name]
    assert networks.main(arguments) == 0
    assert not docker.stopped


def test_a_network_with_other_addresses_is_named_and_nothing_goes_on(
    docker: Docker, capsys: pytest.CaptureFixture[str]
) -> None:
    docker.networks["lab_watch"] = "172.30.0.0/16"
    assert networks.main([]) == 1
    said = capsys.readouterr().err
    assert "lab_watch" in said
    assert "lab_pages" not in said
    assert "make up" in said
    assert not docker.stopped


def test_a_start_stops_everything_once_to_change_the_networks(docker: Docker) -> None:
    docker.networks["lab_pages"] = "172.30.0.0/16"
    assert networks.main(["--renew"]) == 0
    assert docker.stopped == 1


@pytest.mark.parametrize("right", [True, False])
def test_no_secret_changes_before_the_networks_are_right(
    docker: Docker, monkeypatch: pytest.MonkeyPatch, right: bool
) -> None:
    """Its last step starts everything again, and by then the passwords have changed."""
    if not right:
        docker.networks["lab_pages"] = "172.30.0.0/16"
    changed: list[set[str]] = []

    def change_all(names: set[str]) -> int:
        changed.append(names)
        return 0

    monkeypatch.setattr(new_secrets, "change_all", change_all)
    monkeypatch.setattr("sys.argv", ["new_secrets.py", "DB_GITEA_PASSWORD"])
    assert new_secrets.main() == (0 if right else 1)
    assert changed == ([{"DB_GITEA_PASSWORD"}] if right else [])


@pytest.mark.parametrize("right", [True, False])
@pytest.mark.parametrize("command", [["deploy.sh", "next"], ["restore.sh", "gitea"]])
def test_a_script_asks_docker_for_nothing_before_the_networks_are_right(
    tmp_path: Path, command: list[str], right: bool
) -> None:
    """A copy of the script, with stand-ins for the two programs that it uses."""
    script, *arguments = command
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / script, tmp_path / "scripts")
    (tmp_path / "stack").mkdir()
    (tmp_path / ".env").touch()
    asked = tmp_path / "asked"
    asked.touch()
    for name, does in (("uv", f"exit {0 if right else 1}"), ("docker", f'echo "$*" >> {asked}')):
        tool = tmp_path / name
        tool.write_text(f"#!/bin/sh\n{does}\n")
        tool.chmod(0o755)
    done = subprocess.run(  # noqa: S603 - our own script
        [tmp_path / "scripts" / script, *arguments], capture_output=True, text=True, timeout=30,
        check=False, env={"PATH": f"{tmp_path}:{os.defpath}"},
    )  # fmt: skip
    assert bool(asked.read_text()) == right, done.stderr
    assert right or done.returncode != 0
