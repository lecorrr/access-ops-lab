"""The commands of the desk. Each one reads its arguments and calls a use case.

Whatever needs the tables is imported inside a command: Django has to be set up first.
"""

import argparse
import os
import sys
import time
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
    chosen = build_parser().parse_args(arguments)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "accessops.settings")
    try:
        django.setup()
        company = load(settings.COMPANY_DIR)
        runbooks = load_runbooks(company, settings.RUNBOOKS_DIR)
        return int(COMMANDS[chosen.command](chosen, company, runbooks) or 0)
    except (CompanyError, ImproperlyConfigured, DeskError, OutsideError) as error:
        print(f"accessops: {error}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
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
    copy = add("back-up", "make a copy of a service now, and wait until it is there")
    copy.add_argument("service")
    copy.add_argument("--wait", type=int, default=600, metavar="SECONDS")
    fetch = add("fetch-copy", "take a copy out of the repository, for scripts/restore.sh")
    fetch.add_argument("service")
    fetch.add_argument("snapshot", nargs="?", default="", help="how its id begins; else the newest")
    tool = add("restic", "run restic itself on the repository of the copies")
    tool.add_argument("arguments", nargs=argparse.REMAINDER)
    page = add("docs", "write the register as a page that people can read")
    page.add_argument("file", type=Path)
    page.add_argument("--check", action="store_true", help="only say whether it is up to date")
    users = add("import-users", "take the user list exported from a service without an API")
    users.add_argument("service")
    users.add_argument("file", type=Path, help="a CSV file, or - for the standard input")
    new = add("new-password", "order a new sign-in password, when no operator can sign in")
    new.add_argument("login")
    # Only the key of the pages opens envelopes, so this one works in their container.
    hand = add("hand-over", "print somebody's first sign-in password, once (in the web container)")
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
    from accessops.usecases.base import CONSOLE
    from accessops.usecases.controls import ask_to_run

    ask_to_run(CONSOLE, company, chosen.control, datetime.now(UTC))
    print(f"asked the runner for {chosen.control}")


def _back_up(chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]) -> None:
    """A deploy asks for it: the copy has to exist before the tables change."""
    from accessops.registers.models import Order, OrderKind
    from accessops.usecases import orders
    from accessops.usecases.base import CONSOLE

    order = orders.place(CONSOLE, OrderKind.BACK_UP, datetime.now(UTC), chosen.service)
    until = time.monotonic() + chosen.wait
    while order.status in {Order.Status.WAITING, Order.Status.RUNNING}:
        if time.monotonic() > until:
            raise DeskError(f"no copy of {chosen.service} after {chosen.wait} s: is the runner up?")
        time.sleep(0.5)
        order.refresh_from_db()
    if order.status == Order.Status.FAILED:
        raise DeskError(f"no copy of {chosen.service}: {order.result}")
    print(f"{chosen.service}: {order.result}")


def _fetch_copy(
    chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]
) -> None:
    from accessops import wiring
    from accessops.settings import folder
    from accessops.usecases import backups

    target = folder("DESK_WORK_DIR") / "restore"
    found = backups.fetch(company, chosen.service, wiring.restic(), target, chosen.snapshot)
    copy = found.snapshot
    print(f"{found.folder}: copy {copy.snapshot_id[:8]} of {copy.taken_at:%Y-%m-%d %H:%M:%S} UTC")


def _restic(chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]) -> int:
    from accessops import wiring

    return wiring.restic().by_hand(chosen.arguments)


def _docs(chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]) -> int:
    from accessops.company.page import register_page

    fresh = register_page(company)
    if not chosen.check:
        chosen.file.write_text(fresh, encoding="utf-8")
        print(f"wrote {chosen.file}")
        return 0
    if chosen.file.exists() and chosen.file.read_text(encoding="utf-8") == fresh:
        return 0
    print(f"accessops: {chosen.file} does not match company/: make docs", file=sys.stderr)
    return 1


def _import_users(
    chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]
) -> None:
    from accessops.connectors.tables import parse_users
    from accessops.usecases import by_hand
    from accessops.usecases.base import CONSOLE

    from_input = str(chosen.file) == "-"
    text = sys.stdin.read() if from_input else chosen.file.read_text(encoding="utf-8")
    accounts = parse_users(chosen.file.name, text)
    outcome = by_hand.import_list(CONSOLE, company, chosen.service, accounts, datetime.now(UTC))
    print(f"{chosen.service}: {len(accounts)} accounts, {outcome.waiting} tasks, "
          f"{outcome.findings} findings")  # fmt: skip


def _new_password(
    chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]
) -> None:
    """The way back in when the only operators have lost their passwords or let them expire."""
    from accessops.registers.models import OrderKind
    from accessops.usecases import orders
    from accessops.usecases.base import CONSOLE

    service = company.about.sign_in
    orders.place(CONSOLE, OrderKind.RESET_PASSWORD, datetime.now(UTC), service, chosen.login)
    print(f"the runner makes it now; then, in the web container: hand-over {chosen.login}")


def _hand_over(
    chosen: argparse.Namespace, company: Company, runbooks: Mapping[str, Runbook]
) -> None:
    """For the very first operator, when nobody can sign in yet to hand over anything."""
    from accessops import wiring
    from accessops.usecases import envelopes
    from accessops.usecases.base import CONSOLE

    now = datetime.now(UTC)
    for envelope in envelopes.to_hand_over(CONSOLE, company, now):
        if envelope.person.login == chosen.login:
            store = wiring.envelopes()
            print(envelopes.hand_over(CONSOLE, company, envelope.pk, store, now))
            return
    raise NotFound(f"no unopened sign-in password for {chosen.login}")


COMMANDS: dict[str, Callable[[argparse.Namespace, Company, Mapping[str, Runbook]], int | None]] = {
    "check": _check,
    "migrate": _migrate,
    "run": _run,
    "prepare-backups": _prepare_backups,
    "ask": _ask,
    "back-up": _back_up,
    "fetch-copy": _fetch_copy,
    "restic": _restic,
    "docs": _docs,
    "import-users": _import_users,
    "new-password": _new_password,
    "hand-over": _hand_over,
}
