"""The commands of the desk. Each one reads its arguments and calls a use case.

Whatever needs the tables is imported inside a command: Django has to be set up first.
"""

import argparse
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import django
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command

from accessops import __version__
from accessops.company import Company, CompanyError, Runbook, load, load_runbooks
from accessops.ports import OutsideError
from accessops.usecases.errors import DeskError, NotFound


def main(arguments: Sequence[str] | None = None) -> int:
    chosen = _parser().parse_args(arguments)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "accessops.settings")
    try:
        django.setup()
        company = load(settings.COMPANY_DIR)
        runbooks = load_runbooks(company, settings.RUNBOOKS_DIR)
        return int(COMMANDS[chosen.command](chosen, company, runbooks) or 0)
    except (CompanyError, ImproperlyConfigured, DeskError, OutsideError) as error:
        print(f"accessops: {error}", file=sys.stderr)
        return 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="accessops", description="The operations desk.")
    parser.add_argument("--version", action="version", version=f"accessops {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name: str, about: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=about, description=about)

    add("check", "read the register and the runbooks, and say what is wrong with them")
    add("migrate", "update the tables, and refuse a register that has lost something in use")
    add("run", "do the regular duties, the orders from the pages and the messages")
    add("prepare-backups", "create the backup repository unless it is there")
    ask = add("ask", "ask the runner to do a regular duty now")
    ask.add_argument("control")
    users = add("import-users", "take the user list exported from a service without an API")
    users.add_argument("service")
    users.add_argument("file", type=Path, help="a CSV file, or - for the standard input")
    hand = add("hand-over", "print somebody's first sign-in password, once")
    hand.add_argument("login")
    return parser


def _check(chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]) -> None:
    print(
        f"{company.about.name}: {len(company.services)} services, "
        f"{len(company.credentials)} credentials, {len(company.controls)} controls, "
        f"{len(runbooks)} runbooks"
    )


def _migrate(chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]) -> int:
    from accessops.usecases.register_checks import dangling

    call_command("migrate", interactive=False, verbosity=1)
    lost = dangling(company)
    for line in lost:
        print(f"accessops: {line}", file=sys.stderr)
    return int(bool(lost))


def _run(chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]) -> int:
    from accessops import runner, wiring

    port = int(os.environ.get("DESK_METRICS_PORT", "9102"))
    return runner.run(company, runbooks, wiring.outside(company), port)


def _prepare_backups(
    chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]
) -> None:
    from accessops import wiring

    wiring.restic().prepare()
    print("the backup repository is ready")


def _ask(chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]) -> None:
    from accessops.usecases.base import RUNNER
    from accessops.usecases.controls import ask_to_run

    ask_to_run(RUNNER, company, chosen.control, datetime.now(UTC))
    print(f"asked the runner for {chosen.control}")


def _import_users(
    chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]
) -> None:
    from accessops.connectors.tables import parse_users
    from accessops.usecases import by_hand
    from accessops.usecases.base import RUNNER

    from_input = str(chosen.file) == "-"
    text = sys.stdin.read() if from_input else chosen.file.read_text(encoding="utf-8")
    accounts = parse_users(chosen.file.name, text)
    outcome = by_hand.import_list(RUNNER, company, chosen.service, accounts, datetime.now(UTC))
    print(f"{chosen.service}: {len(accounts)} accounts, {outcome.waiting} tasks, "
          f"{outcome.findings} findings")  # fmt: skip


def _hand_over(
    chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]
) -> None:
    """For the very first operator, when nobody can sign in yet to hand over anything."""
    from accessops import wiring
    from accessops.usecases import envelopes
    from accessops.usecases.base import RUNNER

    now = datetime.now(UTC)
    for envelope in envelopes.to_hand_over(RUNNER, company, now):
        if envelope.person.login == chosen.login:
            store = wiring.envelopes()
            print(envelopes.hand_over(RUNNER, company, envelope.pk, store, now))
            return
    raise NotFound(f"no unopened sign-in password for {chosen.login}")


COMMANDS: dict[str, Callable[[argparse.Namespace, Company, Mapping[str, Runbook]], int | None]] = {
    "check": _check,
    "migrate": _migrate,
    "run": _run,
    "prepare-backups": _prepare_backups,
    "ask": _ask,
    "import-users": _import_users,
    "hand-over": _hand_over,
}
