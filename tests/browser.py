"""A browser without a screen: cookies, pages, and forms filled in the way a person does it."""

import hashlib
import hmac
import struct
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

REDIRECTS = 20
BLOCKS = ("section", "tr", "li")
SILENT = ("script", "style")
CODE_SECONDS = 30  # a one-time code is shown for as long as this


@dataclass(slots=True)
class Form:
    action: str
    fields: dict[str, str] = field(default_factory=dict)
    # What is written on a button, and what pressing it adds to the fields.
    buttons: dict[str, dict[str, str]] = field(default_factory=dict)
    around: str = ""  # the words of the table row or the list item that it stands in


@dataclass(frozen=True, slots=True)
class Page:
    address: str
    status: int
    source: str
    text: str
    blocks: Mapping[str, tuple[str, ...]]  # the words of every section, table row and list item
    forms: tuple[Form, ...]
    said: tuple[str, ...]  # what the page answers to the last thing one did
    refused: tuple[str, ...]

    def row(self, *words: str) -> str:
        """The first table row with all of these words, or an empty string."""
        rows = self.blocks["tr"]
        return next((row for row in rows if all(word in row for word in words)), "")

    def form(self, button: str, beside: str = "") -> Form:
        fitting = [one for one in self.forms if button in one.buttons and beside in one.around]
        if not fitting:
            where = f" beside {beside!r}" if beside else ""
            raise LookupError(f"{self.address} has no button {button!r}{where}")
        return fitting[0]

    def form_with(self, name: str) -> Form | None:
        return next((one for one in self.forms if name in one.fields), None)


class Browser:
    """Keeps every cookie. Real browsers send the ones marked Secure to localhost as well.

    `reach` turns an address named in a page into the one it is really asked at. Inside the lab's
    network the services have other names than people know them by.
    """

    def __init__(self, http: httpx.Client, reach: Callable[[str], str] = str) -> None:
        self._http = http
        self._reach = reach
        self._cookies: dict[str, str] = {}

    def get(self, address: str, **options: Any) -> httpx.Response:
        return self._send("GET", address, **options)

    def post(self, address: str, **options: Any) -> httpx.Response:
        return self._send("POST", address, **options)

    def fetch(self, address: str) -> tuple[str, httpx.Response]:
        """Go there and wherever it sends us; where that was, and the answer as it came."""
        return self._follow(address, self.get(address))

    def open(self, address: str) -> Page:
        return read(*self.fetch(address))

    def submit(
        self, page: Page, form: Form, values: Mapping[str, str], button: str = "", **options: Any
    ) -> Page:
        """Fill in the form, press the button, and look at what comes back."""
        data = {**form.fields, **values, **(form.buttons[button] if button else {})}
        address = urljoin(page.address, form.action)
        return read(*self._follow(address, self.post(address, data=data, **options)))

    def _follow(self, address: str, answer: httpx.Response) -> tuple[str, httpx.Response]:
        for _ in range(REDIRECTS):
            if not answer.is_redirect:
                return address, answer
            address = urljoin(address, answer.headers["location"])
            answer = self.get(address)
        raise RuntimeError(f"{address}: sent around in circles")

    def _send(self, method: str, address: str, **options: Any) -> httpx.Response:
        cookie = "; ".join(f"{name}={value}" for name, value in self._cookies.items())
        answer = self._http.request(
            method, self._reach(address), headers={"Cookie": cookie}, **options
        )
        self._http.cookies.clear()
        for line in answer.headers.get_list("set-cookie"):
            name, _, value = line.split(";")[0].partition("=")
            self._cookies[name] = value
        return answer


def read(address: str, answer: httpx.Response) -> Page:
    reader = _Reader()
    reader.feed(answer.text)
    reader.close()
    return Page(
        address,
        answer.status_code,
        answer.text,
        reader.words(reader.everything),
        {tag: tuple(reader.words(one) for one in reader.blocks[tag]) for tag in BLOCKS},
        tuple(reader.finished_forms()),
        tuple(reader.words(one) for one, error in reader.notes if not error),
        tuple(reader.words(one) for one, error in reader.notes if error),
    )


class _Reader(HTMLParser):
    """Collects words into everything that is open around them."""

    def __init__(self) -> None:
        super().__init__()
        self.everything: list[str] = []
        self.blocks: dict[str, list[list[str]]] = {tag: [] for tag in BLOCKS}
        self.notes: list[tuple[list[str], bool]] = []
        self._open: list[tuple[str, list[str]]] = []
        self._forms: list[tuple[Form, list[str]]] = []
        self._form: Form | None = None
        self._select = ""
        self._silent = False

    @staticmethod
    def words(pieces: list[str]) -> str:
        return " ".join(" ".join(pieces).split())

    def finished_forms(self) -> list[Form]:
        for form, around in self._forms:
            form.around = self.words(around)
        return [form for form, _ in self._forms]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        self._silent = self._silent or tag in SILENT
        if tag in BLOCKS:
            self.blocks[tag].append(self._collect(tag))
        elif given.get("role") in {"status", "alert"}:
            wrong = given["role"] == "alert" or "error" in given.get("class", "").split()
            self.notes.append((self._collect(tag), wrong))
        if tag == "form":
            self._form = Form(given.get("action", ""))
            row = [words for name, words in self._open if name in {"tr", "li"}]
            self._forms.append((self._form, row[-1] if row else []))
        elif self._form is not None:
            self._field(self._form, tag, given)

    def _field(self, form: Form, tag: str, given: Mapping[str, str]) -> None:
        name, value = given.get("name", ""), given.get("value", "")
        if tag == "button":
            self._collect(tag, {name: value} if name else {})
        elif tag == "select":
            self._select = name
        elif tag == "option" and ("selected" in given or self._select not in form.fields):
            form.fields[self._select] = value
        elif tag == "textarea" or (
            tag == "input"
            and name
            and given.get("type") != "file"
            and (given.get("type") not in {"radio", "checkbox"} or "checked" in given)
        ):
            form.fields[name] = value

    def _collect(self, tag: str, pressed: dict[str, str] | None = None) -> list[str]:
        words: list[str] = []
        self._open.append((tag, words))
        if pressed is not None:
            self._pressed = pressed
        return words

    def handle_data(self, data: str) -> None:
        if self._silent:
            return
        self.everything.append(data)
        for _, words in self._open:
            words.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in SILENT:
            self._silent = False
        elif tag == "form":
            self._form = None
        if self._open and self._open[-1][0] == tag:
            _, words = self._open.pop()
            if tag == "button" and self._form is not None:
                self._form.buttons[self.words(words)] = self._pressed


def one_time_code(secret: bytes, at: float | None = None) -> str:
    """RFC 6238 with the usual settings: SHA-1, six digits, thirty seconds."""
    moment = time.time() if at is None else at
    step = int(moment // CODE_SECONDS)
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    start = digest[-1] & 15
    number = struct.unpack(">I", digest[start : start + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"
