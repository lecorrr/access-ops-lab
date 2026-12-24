"""The lab from the outside: its containers, the HR table, and what the services themselves say."""

import csv
import os
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from accessops.company import load
from accessops.connectors.openbao import BaoSecrets, OpenBao
from tests.browser import Browser

ROOT = Path(__file__).resolve().parents[2]
HR_TABLE = ROOT / "stack/hr/people.csv"


class Lab:
    def __init__(self) -> None:
        self.company = load(ROOT / "company")
        # trust_env: these calls carry passwords and must not go through a proxy.
        self.http = httpx.Client(timeout=30, trust_env=False)

    def address(self, service_id: str) -> str:
        url = httpx.URL(self.company.service(service_id).url)
        return f"{url.scheme}://{url.netloc.decode()}"

    def secret(self, name: str) -> str:
        value = os.environ.get(name)
        if not value:
            raise SystemExit(f"{name} is not set: start this with make day")
        return value

    def table(self, question: str) -> list[list[str]]:
        """What the desk's own database answers."""
        psql = ("exec", "-T", "postgres", "psql", "-U", "postgres", "accessops", "-AtF", "\t")
        return [row.split("\t") for row in self.compose(*psql, "-c", question).splitlines()]

    def compose(self, *arguments: str) -> str:
        done = subprocess.run(
            ["docker", "compose", *arguments], cwd=ROOT, capture_output=True, text=True, check=False
        )
        if done.returncode:
            raise RuntimeError(f"docker compose {' '.join(arguments)}: {done.stderr.strip()}")
        return done.stdout.strip()

    def kept_password(self, path: str) -> str:
        """What the desk itself signs in with, read with the runner's key."""
        bao = OpenBao(
            self.address("openbao"), self.secret("OPENBAO_ROLE_ID"),
            self.secret("OPENBAO_SECRET_ID"),
        )  # fmt: skip
        try:
            return BaoSecrets(bao).read(path).values["current"]
        finally:
            bao.api.close()

    # --- the HR table, which in a real company comes out of the HR system

    def staff(self) -> list[dict[str, str]]:
        with HR_TABLE.open(encoding="utf-8", newline="") as file:
            return list(csv.DictReader(file))

    def hire(self, full_name: str, email: str, position: str, manager: str, today: date) -> None:
        rows = self.staff()
        boss = next(row for row in rows if row["email"].startswith(f"{manager}@"))
        number = max(int(row["employee_id"][1:]) for row in rows) + 1
        rows.append(
            {
                "employee_id": f"D{number:03d}", "full_name": full_name, "email": email,
                "department": boss["department"], "position": position,
                "manager_id": boss["employee_id"], "start_date": today.isoformat(), "last_day": "",
            }
        )  # fmt: skip
        self.save_staff(rows)

    def ends_work(self, email: str, last_day: date) -> None:
        rows = self.staff()
        next(row for row in rows if row["email"] == email)["last_day"] = last_day.isoformat()
        self.save_staff(rows)

    @staticmethod
    def save_staff(rows: list[dict[str, str]]) -> None:
        """In one step: the runner may be reading it."""
        fresh = HR_TABLE.with_name("people.csv.new")
        with fresh.open("w", encoding="utf-8", newline="") as file:
            table = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
            table.writeheader()
            table.writerows(rows)
        fresh.replace(HR_TABLE)

    # --- Gitea and Mattermost, asked as the person

    def enter_gitea(self, login: str, first: str, chosen: str) -> None:
        """The first sign-in, which makes everybody choose a password of their own."""
        browser = Browser(self.http)
        page = browser.open(f"{self.address('gitea')}/user/login")
        form = page.form_with("user_name")
        if form is None:
            raise RuntimeError("Gitea shows no sign-in form")
        page = browser.submit(page, form, {"user_name": login, "password": first})
        form = page.form_with("retype")
        if form is None:
            raise RuntimeError(f"Gitea did not ask {login} for a new password")
        browser.submit(page, form, {"password": chosen, "retype": chosen})

    def gitea_knows(self, login: str, password: str) -> dict[str, Any]:
        """Their own account as Gitea describes it to them, or nothing when it refuses them."""
        url = f"{self.address('gitea')}/api/v1/user"
        answer = self.http.get(url, auth=(login, password))
        if answer.status_code in {401, 403}:
            return {}
        return dict(answer.raise_for_status().json())

    def make_admin_behind_the_desk(self, login: str, password: str) -> None:
        """What somebody with the emergency password can do without telling anybody."""
        api = f"{self.address('gitea')}/api/v1/admin/users"
        emergency = ("root-admin", self.secret("GITEA_ADMIN_PASSWORD"))
        email = f"{login}@elsewhere.example"
        person = {"username": login, "email": email, "password": password,
                  "must_change_password": False}  # fmt: skip
        self.http.post(api, json=person, auth=emergency).raise_for_status()
        change = self.http.patch(f"{api}/{login}", json={"admin": True}, auth=emergency)
        change.raise_for_status()

    def enter_mattermost(self, login: str, password: str) -> str:
        """The token of a new session, or nothing when the password is not the right one."""
        url = f"{self.address('mattermost')}/api/v4/users/login"
        answer = self.http.post(url, json={"login_id": login, "password": password})
        if answer.status_code == 401:
            return ""
        return str(answer.raise_for_status().headers["token"])

    def mattermost_knows(self, token: str) -> bool:
        url = f"{self.address('mattermost')}/api/v4/users/me"
        answer = self.http.get(url, headers={"Authorization": f"Bearer {token}"})
        return answer.status_code == 200

    def newest_in_channel(self) -> str:
        """The last message in the desk's own channel."""
        token = self.enter_mattermost("root-admin", self.secret("MATTERMOST_ADMIN_PASSWORD"))
        api = f"{self.address('mattermost')}/api/v4"
        mine = {"Authorization": f"Bearer {token}"}
        team = self.http.get(f"{api}/teams/name/dzvin", headers=mine).raise_for_status().json()
        path = f"{api}/teams/{team['id']}/channels/name/it-desk"
        channel = self.http.get(path, headers=mine).raise_for_status().json()
        posts = self.http.get(
            f"{api}/channels/{channel['id']}/posts", params={"per_page": 1}, headers=mine
        )
        found = posts.raise_for_status().json()
        self.http.post(f"{api}/users/logout", headers=mine)
        return str(found["posts"][found["order"][0]]["message"]) if found["order"] else ""
