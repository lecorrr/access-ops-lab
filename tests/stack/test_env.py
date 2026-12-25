"""Every secret of the lab can be changed, and a change that breaks off loses nothing."""

import re
from pathlib import Path

import bootstrap
import make_env
import new_secrets
import pytest
import yaml

from accessops.company import load

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    file = tmp_path / ".env"
    file.write_text("# kept\nFIRST=1\nGITEA_ADMIN_PASSWORD=old\nLAST=x=y\n")
    monkeypatch.setattr(bootstrap, "ENV_FILE", file)
    return file


class Gitea:
    """Takes a new password from whoever knows the current one."""

    def __init__(self, password: str) -> None:
        self.password = password
        self.breaks_off = False

    def take(self, env: dict[str, str], fresh: str) -> None:
        if env["GITEA_ADMIN_PASSWORD"] != self.password:
            raise RuntimeError("401")
        self.password = fresh
        if self.breaks_off:
            raise KeyboardInterrupt


@pytest.fixture
def gitea(monkeypatch: pytest.MonkeyPatch) -> Gitea:
    server = Gitea("old")
    monkeypatch.setitem(new_secrets.CHANGES, "GITEA_ADMIN_PASSWORD", ("", server.take))
    monkeypatch.setitem(
        new_secrets.LETS_IN, "GITEA_ADMIN_PASSWORD", lambda password: password == server.password
    )
    return server


def test_the_example_names_everything_and_holds_no_value() -> None:
    lines = (ROOT / ".env.example").read_text().splitlines()
    named = [line for line in lines if line and not line.startswith("#")]
    versions = {"DESK_VERSION", "DESK_PREVIOUS_VERSION"}
    expected = {*make_env.GENERATED, new_secrets.HOOK, *versions}
    assert sorted(named) == sorted(f"{name}=" for name in expected)


def test_the_example_names_the_addresses_that_the_networks_have() -> None:
    [named] = re.findall(r"^#SUBNET=(.+)$", (ROOT / ".env.example").read_text(), re.MULTILINE)
    used = re.findall(r"\$\{SUBNET:-(.+?)\}", (ROOT / "compose.yaml").read_text())
    assert set(used) == {named}


def rows(section: str) -> dict[str, set[str]]:
    """The first and the last column of a table in the list of secrets, only what is `quoted`."""
    text = (ROOT / "docs/uk/runbooks/secrets.md").read_text()
    its_part = text.split(f"## {section}\n")[1].split("\n## ")[0]
    quoted = re.compile(r"`([^`]+)`")
    return {
        name: set(quoted.findall(last))
        for first, last in re.findall(r"^\|(.+?)\|.*\|(.+)\|$", its_part, re.MULTILINE)
        for name in quoted.findall(first)
    }


def test_the_list_of_secrets_says_which_container_is_given_which() -> None:
    services = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]
    del services["stack-tests"]  # knows everything, and runs on a stand only
    assert rows("У файлі .env на сервері") == {
        name: {
            service
            for service, given in services.items()
            if re.search(rf"\$\{{{name}[:}}]", str(given))
        }
        for name in {*make_env.GENERATED, new_secrets.HOOK}
    }


def test_the_list_of_secrets_has_everything_that_openbao_keeps() -> None:
    kept = {one.kept_in for one in load(ROOT / "company").credentials}
    assert set(rows("В OpenBao")) == {place for place in kept if place.startswith("ops/")}


def test_every_secret_can_be_changed_or_says_why_not() -> None:
    known = set(new_secrets.CHANGES) | set(new_secrets.BY_HAND) | {new_secrets.HOOK}
    assert known == set(make_env.GENERATED) | {new_secrets.HOOK}
    assert not set(new_secrets.CHANGES) & set(new_secrets.BY_HAND)


def test_what_the_compose_file_asks_for_is_made_by_somebody() -> None:
    asked = set(re.findall(r"\$\{([A-Z_]+)", (ROOT / "compose.yaml").read_text()))
    # The first is written by the bootstrap, the second by a deploy, the third by a person.
    made = set(make_env.GENERATED) | {new_secrets.HOOK, "DESK_VERSION", "SUBNET"}
    assert made - asked == {"GITEA_ADMIN_PASSWORD", "MATTERMOST_ADMIN_PASSWORD"}
    assert asked <= made


def test_a_file_begun_by_hand_gets_the_secrets_and_lets_nobody_else_read_them(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(make_env, "ENV_FILE", env_file)
    env_file.write_text("GITEA_ADMIN_PASSWORD=old\nSUBNET=10.0.0")  # some editors end it so
    env_file.chmod(0o664)
    for _ in range(2):
        assert make_env.main() == 0
        assert env_file.stat().st_mode & 0o777 == 0o600
        env = bootstrap.read_env()
        assert env.keys() == {"SUBNET", *make_env.GENERATED}
        assert (env["SUBNET"], env["GITEA_ADMIN_PASSWORD"]) == ("10.0.0", "old")


def test_a_change_touches_one_line_and_nobody_else_can_read_the_file(env_file: Path) -> None:
    bootstrap.remember({"FIRST": "2", "NEW": "3", "LAST": None})
    assert env_file.read_text() == "# kept\nGITEA_ADMIN_PASSWORD=old\nFIRST=2\nNEW=3\n"
    assert env_file.stat().st_mode & 0o777 == 0o600


def test_a_new_password_is_in_the_service_and_in_the_file(env_file: Path, gitea: Gitea) -> None:
    new_secrets.change("GITEA_ADMIN_PASSWORD")
    assert gitea.password not in ("", "old")
    assert bootstrap.read_env() == {
        "FIRST": "1", "GITEA_ADMIN_PASSWORD": gitea.password, "LAST": "x=y",
    }  # fmt: skip


def test_what_a_broken_run_began_the_next_one_finishes(env_file: Path, gitea: Gitea) -> None:
    gitea.breaks_off = True
    with pytest.raises(KeyboardInterrupt):
        new_secrets.change("GITEA_ADMIN_PASSWORD")
    taken = gitea.password
    assert bootstrap.read_env()["GITEA_ADMIN_PASSWORD"] == "old"

    gitea.breaks_off = False
    new_secrets.change("GITEA_ADMIN_PASSWORD")
    assert gitea.password == taken
    assert bootstrap.read_env()["GITEA_ADMIN_PASSWORD"] == taken
    assert "GITEA_ADMIN_PASSWORD_BEGUN" not in bootstrap.read_env()


def test_a_password_that_would_break_out_of_the_statement_is_refused() -> None:
    with pytest.raises(ValueError, match="not be safe"):
        bootstrap.set_database_password("backup", "x'; DROP DATABASE gitea; --")
