#!/usr/bin/env python3
"""The user lists that the admin pages of the paid services would export.

The lab has no CRM and no mail server. These lists come from the same standards as the register,
so they agree with it, except for the slips below: the kind that real lists are full of. Only
OpenBao is really here, so whoever is on its list is let into it as well.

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
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from accessops.company import Company, load
from accessops.connectors.tables import USER_COLUMNS, HrFile
from accessops.core.access import Entitlement
from accessops.core.logins import login_for

ROOT = Path(__file__).resolve().parents[1]
LISTS = ROOT / "stack/saas"
OPENBAO = "http://localhost:8407"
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
        case "openbao" | "registrar":
            # A list of names is all that these two can give.
            return [replace(row, seen_days_ago=None) for row in rows.values()]
    return list(rows.values())


def write(company: Company, today: date) -> list[Path]:
    LISTS.mkdir(exist_ok=True)
    written = []
    for service in company.services:
        if not service.by_hand or not service.roles:
            continue
        path = LISTS / f"{service.id}.csv"
        with path.open("w", encoding="utf-8", newline="") as file:
            table = csv.writer(file)
            table.writerow(USER_COLUMNS)
            for row in with_slips(service.id, usual(company, service.id, today)):
                ago = row.seen_days_ago
                seen = "" if ago is None else (today - timedelta(days=ago)).isoformat()
                table.writerow([row.login, row.email, row.role, "true", seen])
        written.append(path)
    return written


def let_keepers_in(names: list[str]) -> None:
    """The first password is a random one that nobody keeps: a keeper comes and types their own."""
    lines = (ROOT / ".env").read_text().splitlines()
    password = next(one.partition("=")[2] for one in lines if one.startswith("OPENBAO_ADMIN_"))
    with httpx.Client(base_url=f"{OPENBAO}/v1/auth/userpass", trust_env=False, timeout=30) as bao:
        login = bao.post("/login/root-admin", json={"password": password}).raise_for_status()
        bao.headers["X-Vault-Token"] = login.json()["auth"]["client_token"]
        inside = bao.request("LIST", "/users").raise_for_status().json()["data"]["keys"]
        for name in set(names) - set(inside):
            keeper = {"password": secrets.token_urlsafe(24), "token_policies": ["keeper"]}
            bao.post(f"/users/{name}", json=keeper).raise_for_status()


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
    let_keepers_in(list(usual(company, "openbao", today)))
    for path in lists:
        hand_over(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
