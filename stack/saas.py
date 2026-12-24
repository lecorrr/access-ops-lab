#!/usr/bin/env python3
"""The user lists of the services without an API: what their admin pages would export.

The lab has no CRM and no mail server. These lists come from the same standards as the register,
so they agree with it, except for the slips below: the kind that real lists are full of. Only
OpenBao is really here: its keepers are let in, and its list is the one that it gives.

    uv run stack/saas.py            write the lists and hand them to the desk
    uv run stack/saas.py --write    only write them, to upload stack/saas/*.csv on the pages
"""

import argparse
import csv
import random
import secrets
import subprocess
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from bootstrap import read_env
from keepers import EMERGENCY, Door, table

from accessops.company import Company, load
from accessops.connectors.tables import USER_COLUMNS, HrFile
from accessops.core.access import Entitlement
from accessops.core.logins import login_for

ROOT = Path(__file__).resolve().parents[1]
LISTS = ROOT / "stack/saas"
WAIT_SECONDS = 180


@dataclass(frozen=True, slots=True)
class Row:
    login: str
    email: str
    role: str
    seen_days_ago: int | None = None  # None: the service does not say


def usual(company: Company, service_id: str, today: date) -> dict[str, Row]:
    """Who has an account by the standard, each with the strongest role it gives."""
    service = company.service(service_id)
    rows = {}
    for person in HrFile(ROOT / "stack/hr/people.csv").rows():
        if person.last_day and person.last_day < today:
            continue
        given = company.standards.rules.entitlements(person.department, person.position)
        roles = [role for role in service.ranked if Entitlement(service_id, role) in given]
        if roles:
            login = login_for(person.full_name)
            days = random.Random(f"{service_id} {login}").randint(0, 20)  # noqa: S311 - a picture
            rows[login] = Row(login, person.email, roles[-1], days)
    return rows


def with_slips(service_id: str, rows: dict[str, Row]) -> list[Row]:
    """What nobody noticed, one kind of mistake after another."""
    rows = dict(rows)
    match service_id:
        case "mail":
            rows["test.user"] = Row("test.user", "test.user@dzvin.example", "user")
        case "crm":
            # Left in November, and nobody told whoever looks after the CRM.
            rows["denys.savenko"] = Row("denys.savenko", "denys.savenko@dzvin.example",
                                        "manager", 3)  # fmt: skip
            rows["oleh.honchar"] = replace(rows["oleh.honchar"], role="admin")
            rows["mykyta.oliinyk"] = replace(rows["mykyta.oliinyk"], seen_days_ago=63)
        case "design":
            rows["studio.vesna"] = Row("studio.vesna", "hello@vesna.example", "editor", 58)
            rows["pavlo.diachenko"] = replace(rows["pavlo.diachenko"], seen_days_ago=71)
        case "errors":
            del rows["nazar.kravets"]
            rows["olha.s"] = Row("olha.s", "Olha.Sydorenko@dzvin.example", "member", 34)
        case "server":
            # Whoever installed the machine three years ago.
            rows["ubuntu"] = Row("ubuntu", "", "admin")
        case "registrar":
            # A list of names is all that it can give.
            return [replace(row, seen_days_ago=None) for row in rows.values()]
    return list(rows.values())


def write(company: Company, today: date) -> list[Path]:
    LISTS.mkdir(exist_ok=True)
    written = []
    for service in company.services:
        if not service.by_hand or not service.roles or service.id == "openbao":
            continue
        path = LISTS / f"{service.id}.csv"
        with path.open("w", encoding="utf-8", newline="") as file:
            rows = csv.writer(file)
            rows.writerow(USER_COLUMNS)
            for row in with_slips(service.id, usual(company, service.id, today)):
                ago = row.seen_days_ago
                seen = "" if ago is None else (today - timedelta(days=ago)).isoformat()
                rows.writerow([row.login, row.email, row.role, "true", seen])
        written.append(path)
    return written


def let_keepers_in(names: Iterable[str]) -> Path:
    """The first password is a random one that nobody keeps: a keeper comes and types their own."""
    with Door(EMERGENCY, read_env()["OPENBAO_ADMIN_PASSWORD"]) as door:
        for name in sorted(set(names) - set(door.names())):
            door.let_in(name, secrets.token_urlsafe(24))
        path = LISTS / "openbao.csv"
        path.write_text(table(door.names()), encoding="utf-8")
        return path


def hand_over(path: Path) -> None:
    """Import one list. The runner may still be reading the HR table for the first time."""
    until = time.monotonic() + WAIT_SECONDS
    command = ["docker", "compose", "exec", "-T", "runner",
               "accessops", "import-users", path.stem, "-"]  # fmt: skip
    while True:
        done = subprocess.run(
            command, cwd=ROOT, input=path.read_text(encoding="utf-8"), capture_output=True,
            text=True, check=False,
        )  # fmt: skip
        if done.returncode == 0:
            print(done.stdout.strip())
            return
        if "ще не прочитано" not in done.stderr or time.monotonic() > until:
            raise SystemExit(f"{path.name}: {done.stderr.strip() or done.stdout.strip()}")
        time.sleep(3)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="do not import them")
    chosen = parser.parse_args()
    company, today = load(ROOT / "company"), datetime.now(UTC).date()
    lists = write(company, today)
    if chosen.write:
        print(f"wrote {len(lists)} lists to {LISTS.relative_to(ROOT)}")
        return 0
    for path in [*lists, let_keepers_in(usual(company, "openbao", today))]:
        hand_over(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
