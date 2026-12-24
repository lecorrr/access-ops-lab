"""The people of the day: each with a browser, a password and, where it is asked for, a phone."""

import html
import json
import os
import re
import secrets
from pathlib import Path

from tests.browser import Browser, Page, one_time_code
from tests.day.lab import ROOT, Lab
from tests.day.story import Story

SECOND_FACTOR = "second factor"


class Memory:
    """What the invented people remember between two days. The file is not in git."""

    def __init__(self, path: Path = ROOT / "stack/day.json") -> None:
        self._path = path
        self._known: dict[str, dict[str, str]] = (
            json.loads(path.read_text()) if path.exists() else {}
        )

    def get(self, login: str, what: str) -> str:
        return self._known.get(login, {}).get(what, "")

    def put(self, login: str, what: str, value: str) -> None:
        self._known.setdefault(login, {})[what] = value
        self._save()

    def forget(self, login: str) -> None:
        self._known.pop(login, None)
        self._save()

    def _save(self) -> None:
        descriptor = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as file:
            json.dump(self._known, file, indent=1)


class Refused(Exception):
    """The desk or the sign-in service said no."""


class Colleague:
    def __init__(self, login: str, lab: Lab, story: Story, memory: Memory) -> None:
        self.login = login
        self.lab, self.story, self.memory = lab, story, memory
        self.asked_for: list[str] = []  # what signing in took, beside the password
        self._desk = lab.address("desk")
        self._browser = Browser(lab.http)
        self.page: Page | None = None

    # --- signing in

    def sign_in(self, password: str = "") -> bool:
        """With the first password, or with the one remembered; False when it is refused."""
        password = password or self.memory.get(self.login, "password")
        if not password:
            return False
        self.asked_for = []
        page = self._browser.open(f"{self._desk}/")
        tried = False
        while not page.address.startswith(self._desk):
            if page.form_with("username") is not None:
                if tried:
                    self.memory.forget(self.login)
                    return False
                tried = True
            page = self._answer(page, password)
        if page.status != 200:
            raise Refused(f"{self.login}: {page.text[:200]}")
        self.page = page
        return True

    def _answer(self, page: Page, password: str) -> Page:
        """Whatever the sign-in service wants to know next."""
        if form := page.form_with("username"):
            filled = {"username": self.login, "password": password}
        elif form := page.form_with("password-new"):
            chosen = secrets.token_urlsafe(24)
            self.memory.put(self.login, "password", chosen)
            filled = {"password-new": chosen, "password-confirm": chosen}
            self.asked_for.append("own password")
        elif form := page.form_with("totpSecret"):
            secret = form.fields["totpSecret"]
            self.memory.put(self.login, SECOND_FACTOR, secret)
            filled = {"totp": one_time_code(secret.encode()), "userLabel": "phone"}
            self.asked_for.append(SECOND_FACTOR)
        elif form := page.form_with("otp"):
            secret = self.memory.get(self.login, SECOND_FACTOR)
            if not secret:
                raise Refused(f"the second factor of {self.login} is on a phone this day has not")
            filled = {"otp": one_time_code(secret.encode())}
            self.asked_for.append(SECOND_FACTOR)
        else:
            raise Refused(f"a sign-in page that nobody expected: {page.text[:300]}")
        return self._browser.submit(page, form, filled)

    # --- the pages of the desk

    def open(self, path: str) -> Page:
        self.page = self._browser.open(f"{self._desk}{path}")
        if self.page.status != 200:
            raise Refused(f"{path} for {self.login}: {self.page.status} {self.page.text[:200]}")
        return self.page

    def sees(self, path: str) -> bool:
        """Whether the page opens at all for this person now."""
        page = self._browser.open(f"{self._desk}{path}")
        return page.address.startswith(self._desk) and page.status == 200

    def press(self, button: str, beside: str = "", note: str = "", **values: str) -> Page:
        assert self.page is not None, "look at a page first"
        form = self.page.form(button, beside)
        filled = {**values, **({"note": note} if note else {})}
        return self._arrive(self._browser.submit(self.page, form, filled, button))

    def upload(self, address: str, name: str, content: str) -> Page:
        """Hand over a file in the form that posts to this address."""
        assert self.page is not None, "look at a page first"
        form = next(one for one in self.page.forms if one.action == address)
        files = {"users": (name, content.encode(), "text/csv")}
        return self._arrive(self._browser.submit(self.page, form, {}, files=files))

    def _arrive(self, page: Page) -> Page:
        if page.refused or page.status >= 400:
            raise Refused(f"{self.login}: {' '.join(page.refused) or page.text[:300]}")
        self.page = page
        return page

    def shown_password(self) -> str:
        assert self.page is not None, "look at a page first"
        found = re.search(r'class="password">([^<]+)<', self.page.source)
        if not found:
            raise Refused(f"{self.page.address} shows no password")
        return html.unescape(found[1])

    # --- what operators do

    def order(self, button: str, beside: str = "") -> str:
        """Press a button whose work the runner does, and wait for the result."""
        self.press(button, beside)
        return self.story.until(f"«{button}» {beside}", self._newest_order, 180)

    def _newest_order(self) -> str:
        newest = self.open("/orders/").blocks["tr"][1]
        if "не вдалося" in newest:
            raise Refused(newest)
        return newest if "зроблено" in newest else ""

    def run_control(self, control_id: str) -> str:
        """Ask for one of the regular checks now, and return what it found.

        One that is running already may have begun too early to see what happened since.
        """
        name = next(one.name for one in self.lab.company.controls if one.id == control_id)
        self.story.until(
            f"попередня перевірка {control_id}",
            lambda: "виконується" not in self.open("/controls/").row(name), 120,
        )  # fmt: skip
        self.press("Запустити зараз", beside=name)

        def result() -> str:
            newest = self.open(f"/controls/{control_id}/").blocks["section"][0]
            if "не вдалося перевірити" in newest:
                raise Refused(newest)
            return "" if "чекає на виконавця" in newest or "триває" in newest else newest

        return self.story.until(f"перевірка {control_id}", result, 120)
