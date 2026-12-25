"""The people of the lab: each with a browser, a password and, where it is asked for, a phone."""

import html
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

import httpx

from tests.browser import CODE_SECONDS, Browser, Page, one_time_code
from tests.day.lab import ROOT, Lab
from tests.day.story import Story

SECOND_FACTOR = "second factor"


class Memory:
    """What the invented people remember between two days. The file is not in git."""

    def __init__(self, path: Path = ROOT / "stack/day.json") -> None:
        self._path = path
        self._one_at_a_time = threading.Lock()
        self._known: dict[str, dict[str, str]] = (
            json.loads(path.read_text()) if path.exists() else {}
        )

    def get(self, login: str, what: str) -> str:
        return self._known.get(login, {}).get(what, "")

    def put(self, login: str, what: str, value: str) -> None:
        with self._one_at_a_time:
            self._known.setdefault(login, {})[what] = value
            self._save()

    def forget(self, login: str) -> None:
        with self._one_at_a_time:
            self._known.pop(login, None)
            self._save()

    def forget_password(self, login: str) -> None:
        """It was changed. The phone is still theirs."""
        with self._one_at_a_time:
            self._known.get(login, {}).pop("password", None)
            self._save()

    def _save(self) -> None:
        descriptor = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as file:
            json.dump(self._known, file, indent=1)


class Refused(Exception):
    """The desk or the sign-in service said no."""


class OtherPhone(Refused):
    """Their second factor is on a phone that is not known here."""


class Colleague:
    def __init__(
        self, login: str, lab: Lab, story: Story, memory: Memory, http: httpx.Client | None = None
    ) -> None:
        self.login = login
        self.lab, self.story, self.memory = lab, story, memory
        self.asked_for: list[str] = []  # what signing in took, beside the password
        self.desk = lab.address("desk")
        # People who come at the same time need a connection each.
        self.browser = Browser(http or lab.http)
        self.page: Page | None = None

    # --- signing in

    def sign_in(self, password: str = "") -> bool:
        """With the first password, or with the one remembered; False when it is refused."""
        password = password or self.memory.get(self.login, "password")
        if not password:
            return False
        self.asked_for = []
        page = self.browser.open(f"{self.desk}/")
        tried = False
        while not page.address.startswith(self.desk):
            if page.form_with("username") is not None:
                if tried:
                    self.memory.forget_password(self.login)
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
            filled = {"otp": self._code()}
            self.asked_for.append(SECOND_FACTOR)
        else:
            raise Refused(f"a sign-in page that nobody expected: {page.text[:300]}")
        return self.browser.submit(page, form, filled)

    def _code(self) -> str:
        """What the phone shows. A code opens only once, so a refusal means to wait for the next."""
        secret = self.memory.get(self.login, SECOND_FACTOR)
        refused = self.asked_for.count(SECOND_FACTOR)
        if not secret or refused > 1:
            raise OtherPhone(f"{self.login} signs in with a phone that is not known here")
        if refused:
            time.sleep(CODE_SECONDS - time.time() % CODE_SECONDS)
        return one_time_code(secret.encode())

    # --- the pages of the desk

    def open(self, path: str) -> Page:
        self.page = self.browser.open(f"{self.desk}{path}")
        if self.page.status != 200:
            raise Refused(f"{path} for {self.login}: {self.page.status} {self.page.text[:200]}")
        return self.page

    def sees(self, path: str) -> bool:
        """Whether the page opens at all for this person now."""
        page = self.browser.open(f"{self.desk}{path}")
        return page.address.startswith(self.desk) and page.status == 200

    def press(self, button: str, beside: str = "", note: str = "", **values: str) -> Page:
        assert self.page is not None, "look at a page first"
        form = self.page.form(button, beside)
        filled = {**values, **({"note": note} if note else {})}
        return self._arrive(self.browser.submit(self.page, form, filled, button))

    def upload(self, address: str, name: str, content: str) -> Page:
        """Hand over a file in the form that posts to this address."""
        assert self.page is not None, "look at a page first"
        form = next(one for one in self.page.forms if one.action == address)
        files = {"users": (name, content.encode(), "text/csv")}
        return self._arrive(self.browser.submit(self.page, form, {}, files=files))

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


class Door:
    """How people get in: with what they remember, or with a first password from an operator."""

    def __init__(self, operator: Colleague) -> None:
        self.operator = operator

    def lets_in(self, who: Colleague) -> None:
        try:
            if who.sign_in():
                return
            password = (
                self._console_password(who.login)
                if who.login == self.operator.login
                else self.first_password(who.login)
            )
            if not who.sign_in(password):
                raise RuntimeError(f"{who.login}: the first password was refused")
        except OtherPhone as error:
            raise SystemExit(
                f"{who.login} має другий фактор на телефоні, якого тут не знають.\n"
                f"Прив'язати інший: uv run stack/keycloak.py lost-phone {who.login}\n"
                "Або почати знову: make clean, make up."
            ) from error

    def first_password(self, login: str) -> str:
        """The operator finds the envelope and reads the password out to them."""
        envelopes = f"/envelopes/?q={login}"
        if not self.operator.open(envelopes).row(login):
            self.operator.open(f"/people/{login}/")
            self.operator.order("Новий перший пароль", beside="Keycloak")
            self.operator.open(envelopes)
        self.operator.press("Показати пароль", beside=login)
        return self.operator.shown_password()

    def _console_password(self, login: str) -> str:
        """For the first operator nobody else can open an envelope yet."""
        lab = self.operator.lab
        hand_over = ("exec", "-T", "web", "accessops", "hand-over", login)

        def printed() -> str:
            try:
                return lab.compose(*hand_over)
            except RuntimeError as error:
                if "no unopened" not in str(error):
                    raise
                return ""

        if password := printed():
            return password
        lab.compose("exec", "-T", "runner", "accessops", "new-password", login)
        return self.operator.story.until("пароль із консолі", printed)
