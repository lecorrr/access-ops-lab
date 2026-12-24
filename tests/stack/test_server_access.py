"""Who may sign in to the server: the script, with stand-ins for the tools that change a system."""

import subprocess
from pathlib import Path

import pytest

from accessops.company import load
from accessops.connectors.tables import parse_users

ROOT = Path(__file__).resolve().parents[2]
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGg2bQ0example0of0a0public0key0000000000"
KNOWN = "artur.zinchenko"

# Every one of them writes down what it was asked for, and what came on its standard input.
STAND_IN = """#!/bin/bash
echo "$(basename "$0") $*" >> "$ASKED"
"""
SPECIAL = {
    "id": f'[ "$1" = {KNOWN} ]',
    "getent": "echo docker:x:999:artur.zinchenko,ubuntu; echo sudo:x:27:ubuntu,",
    "ssh-keygen": 'cat > /dev/null; echo "256 SHA256:abc artur (ED25519)"',
    "install": '[ "$1" = -d ] || sed "s/^/  /" >> "$ASKED"',
    "pkill": "exit 1",  # nothing of theirs was running
}


class Server:
    def __init__(self, folder: Path) -> None:
        self._asked = folder / "asked"
        self._tools = folder / "tools"
        self._tools.mkdir()
        for name in ("useradd", "usermod", "rm", *SPECIAL):
            tool = self._tools / name
            tool.write_text(STAND_IN + SPECIAL.get(name, ""))
            tool.chmod(0o755)

    def run(self, *arguments: str, given: str = "") -> subprocess.CompletedProcess[str]:
        self._asked.write_text("")
        return subprocess.run(  # noqa: S603 - our own script
            ["/bin/bash", str(ROOT / "scripts/server-access.sh"), *arguments],
            input=given, capture_output=True, text=True, timeout=10, check=False,
            env={"PATH": f"{self._tools}:/usr/bin:/bin", "ASKED": str(self._asked)},
        )  # fmt: skip

    def asked(self, *names: str) -> list[str]:
        lines = self._asked.read_text().splitlines()
        return [line for line in lines if line.startswith((*names, "  "))]


@pytest.fixture
def server(tmp_path: Path) -> Server:
    return Server(tmp_path)


def test_the_list_is_one_that_the_desk_takes(server: Server) -> None:
    found = parse_users("server", server.run("list").stdout)
    assert [one.login for one in found] == ["artur.zinchenko", "ubuntu"]
    roles = {one.role for one in found}
    assert roles == set(load(ROOT / "company").service("server").ranked)


def test_whoever_comes_in_gets_an_account_a_key_and_docker(server: Server) -> None:
    done = server.run("in", "nina.kozak", given=f"{KEY} somebody@laptop\n")
    assert done.returncode == 0, done.stderr
    assert "SHA256:abc" in done.stdout, "the fingerprint is compared by voice"
    assert server.asked("useradd", "usermod", "install") == [
        "useradd --create-home --shell /bin/bash nina.kozak",
        "usermod --append --groups docker --expiredate  nina.kozak",
        "install -d -m 700 -o nina.kozak -g nina.kozak /home/nina.kozak/.ssh",
        "install -m 600 -o nina.kozak -g nina.kozak /dev/stdin"
        " /home/nina.kozak/.ssh/authorized_keys",
        f"  {KEY} nina.kozak",  # our name for the key, and not what somebody wrote
    ]


@pytest.mark.parametrize(
    "given",
    [
        "",
        "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQC7 somebody@laptop\n",
        "-----BEGIN OPENSSH PRIVATE KEY-----\n",
        f'command="/bin/sh" {KEY}\n',
    ],
)
def test_only_the_public_half_of_a_modern_key_is_taken(server: Server, given: str) -> None:
    assert server.run("in", "nina.kozak", given=given).returncode == 1
    assert server.asked("useradd", "usermod", "install") == []


@pytest.mark.parametrize("login", ["", "root/../x", "-rf", "Nina", "a b"])
@pytest.mark.parametrize("word", ["in", "out"])
def test_a_login_is_one_of_the_register(server: Server, word: str, login: str) -> None:
    assert server.run(word, login, given=f"{KEY}\n").returncode == 1
    assert server.asked("useradd", "usermod", "install", "rm", "pkill") == []


def test_whoever_goes_out_has_no_account_no_key_and_nothing_open(server: Server) -> None:
    done = server.run("out", KNOWN)
    assert done.returncode == 0, done.stderr
    assert server.asked("usermod", "rm", "pkill") == [
        f"usermod --expiredate 1 --groups  {KNOWN}",
        f"rm -f /home/{KNOWN}/.ssh/authorized_keys",
        f"pkill -KILL -u {KNOWN}",
    ]


def test_somebody_who_was_never_here_cannot_go_out(server: Server) -> None:
    done = server.run("out", "stranger")
    assert (done.returncode, done.stderr) == (1, "server-access: stranger has no account here\n")


def test_other_words_are_refused(server: Server) -> None:
    assert server.run("nonsense").returncode == 1
