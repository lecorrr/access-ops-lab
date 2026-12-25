"""At three in the morning nobody checks whether a command from an instruction still exists."""

import re
import shlex
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

from accessops import cli
from accessops.company import load, markdown

ROOT = Path(__file__).resolve().parents[2]
RUNBOOKS = sorted((ROOT / "docs/uk/runbooks").glob("*.md"))
DOCUMENTS = [ROOT / name for name in ("README.md", "README.uk.md", "ARCHITECTURE.md")]
SERVICES = set(yaml.safe_load((ROOT / "compose.yaml").read_text())["services"])
TARGETS = set(re.findall(r"^([a-z-]+):", (ROOT / "Makefile").read_text(), re.MULTILINE))
COMPANY = load(ROOT / "company")

BLOCK = re.compile(r"^( *)```bash\n(.*?)^\1```$", re.MULTILINE | re.DOTALL)
IN_A_SENTENCE = re.compile(r"`((?:make|scripts/|uv run|docker compose) ?[^`]+)`")
PICTURE = re.compile(r"!\[[^\]]+\]\(([^)]+)\)")
# What every server has. Anything else in an instruction is ours, and is looked up below.
OF_THE_SYSTEM = {
    "cat", "cp", "curl", "date", "df", "du", "echo", "free", "git", "grep", "journalctl", "nano",
    "openssl", "ps", "reboot", "sed", "sort", "ssh", "sudo", "tail", "tar", "umask", "uptime",
}  # fmt: skip
TAKE_A_VALUE = {"--tail", "--since", "--timeout", "--wait-timeout", "--format", "--user"}


def commands() -> Iterator[tuple[str, str]]:
    for path in RUNBOOKS + DOCUMENTS:
        text = path.read_text()
        for command in IN_A_SENTENCE.findall(text):
            yield path.stem, " ".join(command.split())
        for _, block in BLOCK.findall(text):
            for line in block.replace("\\\n", " ").splitlines():
                for part in re.split(r"\s(?:\||&&)\s", line.strip()):
                    if part and not part.startswith("#"):
                        yield path.stem, part


COMMANDS = sorted(set(commands()))


def test_the_instructions_have_commands() -> None:
    assert len(COMMANDS) > 50


@pytest.mark.parametrize(("runbook", "command"), COMMANDS)
def test_a_command_in_an_instruction_exists(runbook: str, command: str) -> None:
    assert not (problem := wrong_with(shlex.split(command))), f"{runbook}.md: {command}: {problem}"


@pytest.mark.parametrize(
    "command",
    [
        "make nonsense",
        "scripts/nonsense.sh gitea",
        "uv run stack/nonsense.py",
        "uv run stack/keepers.py nonsense",
        "docker compose restart nonsense",
        "docker compose logs --tail 50 nonsense",
        "docker compose exec nonsense accessops ask access",
        "docker compose exec runner accessops nonsense",
        "docker compose exec runner accessops ask nonsense",
        "docker compose exec runner accessops back-up nonsense",
        "docker compose exec runner accessops back-up gitea --nonsense",
        "nonsense",
    ],
)
def test_a_command_that_does_not_exist_is_noticed(command: str) -> None:
    assert wrong_with(shlex.split(command))


def test_after_new_code_an_instruction_looks_at_the_networks_first() -> None:
    """Compose would move what runs into changed ones, and then nobody finds anybody."""
    next_commands = {
        block.split("git pull\n", 1)[1].split("\n")[0].strip()
        for path in RUNBOOKS
        for _, block in BLOCK.findall(path.read_text())
        if "git pull\n" in block
    }
    assert next_commands
    assert next_commands <= {"make up", "make deploy", "uv run stack/networks.py"}


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda path: path.name)
def test_a_link_in_a_document_leads_somewhere(document: Path) -> None:
    text = document.read_text()
    links = markdown.links(text) + [markdown.Link(picture) for picture in PICTURE.findall(text)]
    ours = [link.address for link in links if not link.is_elsewhere]
    for address in ours:
        file, _, section = address.partition("#")
        target = ROOT / file if file else document
        assert target.exists(), address
        assert not section or section in markdown.sections(target.read_text()), address
    assert ours


def wrong_with(words: list[str]) -> str:
    match words:
        case ["make", *targets]:
            missing = [one for one in targets if "=" not in one and one not in TARGETS]
        case ["uv", "run", script, *arguments]:
            missing = wrong_with_a_script(script, arguments)
        case ["docker", "compose", verb, *rest]:
            missing = wrong_with_compose(verb, rest)
        case ["docker", "builder" | "image" | "ps" | "pull" | "stats" | "system" | "volume", *_]:
            missing = []
        case [tool, *_] if tool.startswith("scripts/"):
            missing = [] if (ROOT / tool).is_file() else [tool]
        case [tool, *_]:
            missing = [] if tool in OF_THE_SYSTEM else [tool]
        case _:
            missing = ["an empty command"]
    return ", ".join(f"no {one}" for one in missing)


def wrong_with_a_script(script: str, arguments: list[str]) -> list[str]:
    if not (ROOT / script).is_file():
        return [script]
    said_there = f"{script} {arguments[0]}" if arguments else script
    return [] if said_there in (ROOT / script).read_text() else [said_there]


def wrong_with_compose(verb: str, rest: list[str]) -> list[str]:
    plain = [
        word for before, word in zip(["", *rest], rest, strict=False)
        if not word.startswith("-") and before not in TAKE_A_VALUE
    ]  # fmt: skip
    if verb not in ("exec", "run"):
        return [one for one in plain if one not in SERVICES]
    service, *inside = plain
    if service not in SERVICES:
        return [service]
    if inside[:1] != ["accessops"]:
        return []
    return wrong_with_our_tool(rest[rest.index("accessops") + 1 :])


def wrong_with_our_tool(arguments: list[str]) -> list[str]:
    try:
        chosen = cli.build_parser().parse_args(arguments)
    except SystemExit:
        return [" ".join(arguments)]
    known = {
        "ask": lambda: chosen.control in {one.id for one in COMPANY.controls},
        "back-up": lambda: COMPANY.service(chosen.service).backup is not None,
        "import-users": lambda: COMPANY.service(chosen.service) is not None,
    }
    try:
        right = known.get(chosen.command, lambda: True)()
    except KeyError:
        right = False
    return [] if right else [" ".join(arguments)]
