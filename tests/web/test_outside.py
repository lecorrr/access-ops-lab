"""What the pages do with machines: the alert hook, the sign-in service, files and headers."""

import base64
import csv
import hashlib
import io
import json
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.db import OperationalError, connection
from django.db.models import Q, QuerySet
from django.test import Client
from django.test.client import FakePayload
from django.urls import reverse
from jwt.algorithms import RSAAlgorithm
from prometheus_client import REGISTRY
from pytest_django import Settings

from accessops import __version__
from accessops.ports import Unavailable
from accessops.registers.models import DeskUser, Envelope, Incident, JournalEntry
from accessops.usecases.base import RUNNER, record
from accessops.usecases.errors import NotFound
from accessops.web.shown import page_of
from accessops.web.views import catalog
from tests.web.conftest import Visit
from tests.web.test_door import CLOSED, address_of
from tests.world import DEVELOPER, OPERATOR, OWNER, SECURITY, SELLER, World

if TYPE_CHECKING:  # the class exists only in the stubs
    from django.test.client import _MonkeyPatchedWSGIResponse as Answer

# --- the alert hook

KEY = {"Authorization": "Bearer only-for-tests"}


def alert(**changes: Any) -> dict[str, Any]:
    """What Alertmanager 0.35 sends about one alert, extra fields included."""
    labels = {"alertname": "CodeDown", "severity": "critical", "service": "code", "job": "probe"}
    return {
        "status": "firing",
        "labels": labels,
        "annotations": {"summary": "не відповідає", "first_step": "журнал", "runbook": "general"},
        "startsAt": "2026-12-24T08:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://prometheus:9090/graph",
        "fingerprint": "c0ffee",
    } | changes


def report(client: Client, *alerts: object, version: str = "4", **headers: str) -> Answer:
    body = {"version": version, "receiver": "desk", "alerts": list(alerts)}
    return client.post(
        reverse("alerts"), json.dumps(body), "application/json", headers=headers or KEY
    )


@pytest.mark.parametrize(
    "shown", ["", "Bearer wrong", "Basic only-for-tests", "only-for-tests", "Bearer ключ"]
)
def test_the_hook_wants_its_key(shown: str, settled: World, visit: Visit) -> None:
    # Being signed in does not help: the key belongs to the monitoring and not to a person.
    for client in (Client(), visit(OPERATOR)):
        assert report(client, alert(), Authorization=shown).status_code == 401
    assert not Incident.objects.exists()


def test_an_alert_opens_one_incident_however_often_it_is_repeated(
    settled: World, visit: Visit
) -> None:
    strict = Client(enforce_csrf_checks=True)  # as the monitoring is: it has no page to come from
    assert report(strict, alert()).json() == {"opened": 1}
    assert report(strict, alert()).json() == {"opened": 0}
    one = Incident.objects.get()
    assert (one.service, one.first_step, one.calmed_at) == ("code", "журнал", None)
    assert report(strict, alert(status="resolved")).json() == {"opened": 0}
    one.refresh_from_db()
    assert one.calmed_at is not None
    assert one.closed_at is None  # a person says what it was


@pytest.mark.parametrize(
    ("alerts", "where"),
    [
        ([], "alerts"),
        ([alert(status="paused")], "alerts.0.status"),
        ([alert(fingerprint="")], "alerts.0.fingerprint"),
        ([alert(labels={"alertname": "X"})], "alerts.0.labels.severity"),
        ([alert(labels={"alertname": "X", "severity": "page"})], "alerts.0.labels.severity"),
    ],
)
def test_an_alert_that_is_not_understood_names_the_field(
    alerts: list[object], where: str, settled: World, visit: Visit
) -> None:
    answer = report(Client(), *alerts)
    assert answer.status_code == 400
    assert where in answer.json()["error"]
    assert not Incident.objects.exists()


def test_a_flood_arrives_whole(settled: World, visit: Visit) -> None:
    """One report of six hundred alerts is longer than any form of ours may be."""
    flood = [
        alert(
            fingerprint=f"f{number}",
            annotations={"summary": "не відповідає " * 20, "first_step": "журнал " * 30},
        )
        for number in range(600)
    ]
    assert len(json.dumps(flood)) > settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    assert report(Client(), *flood).json() == {"opened": 600}
    assert Incident.objects.count() == 600


def test_a_report_without_an_end_is_not_read_to_the_end(
    settled: World, visit: Visit, settings: Settings
) -> None:
    settings.ALERTS_MAX_BYTES = 1000
    assert report(Client(), alert()).status_code == 200
    body = b" " * 5000
    sent = FakePayload(body)
    network: dict[str, Any] = {"wsgi.input": sent}
    answer = Client().post(reverse("alerts"), body, "application/json", headers=KEY, **network)
    assert (answer.status_code, answer.json()) == (413, {"error": "longer than 1000 bytes"})
    assert len(sent) == 5000 - 1001, "the rest was left where it was"


def test_the_hook_reads_only_the_version_it_knows(settled: World, visit: Visit) -> None:
    assert report(Client(), alert(), version="5").status_code == 400
    broken = Client().post(reverse("alerts"), "{", "application/json", headers=KEY)
    assert broken.status_code == 400
    assert Client().get(reverse("alerts"), headers=KEY).status_code == 405


# --- the health check


def test_health_means_that_the_database_answers(db: None, monkeypatch: pytest.MonkeyPatch) -> None:
    fine = Client().get(reverse("health"))
    assert (fine.status_code, fine.json()) == (200, {"status": "ok", "version": __version__})

    def down() -> None:
        raise OperationalError("password for the database: hunter2")

    with monkeypatch.context() as broken:
        broken.setattr(connection, "cursor", down)
        ill = Client().get(reverse("health"))
    assert ill.status_code == 503
    assert "hunter2" not in ill.content.decode()


# --- signing in


class SignInService:
    """The two addresses of Keycloak that the desk itself calls."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.token = ""  # what the next sign-in receives
        self.asked: dict[str, str] = {}
        outer = self

        class Answers(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                public = RSAAlgorithm.to_jwk(outer.key.public_key(), as_dict=True)
                self._say(200, {"keys": [public | {"kid": "k1", "alg": "RS256", "use": "sig"}]})

            def do_POST(self) -> None:
                form = self.rfile.read(int(self.headers["Content-Length"])).decode()
                outer.asked = dict(parse_qsl(form))
                if outer.asked["code"] != "one-time":
                    self._say(400, {"error": "invalid_grant"})
                else:
                    self._say(200, {"id_token": outer.token, "access_token": "opaque"})

            def _say(self, status: int, body: object) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args: object) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Answers)
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        self._thread = threading.Thread(target=self.server.serve_forever)
        self._thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self._thread.join()
        self.server.server_close()


@pytest.fixture(scope="module")
def keycloak() -> Iterator[SignInService]:
    service = SignInService()
    yield service
    service.close()


@pytest.fixture
def signing_in(
    keycloak: SignInService, settled: World, visit: Visit, settings: Settings
) -> SignInService:
    settings.OIDC_OP_TOKEN_ENDPOINT = f"{keycloak.address}/token"
    settings.OIDC_OP_JWKS_ENDPOINT = f"{keycloak.address}/certs"
    return keycloak


def sign_in(
    client: Client,
    service: SignInService,
    login: str = OPERATOR,
    code: str = "one-time",
    wants: str = "/services/",
    key: rsa.RSAPrivateKey | None = None,
    changes: Mapping[str, object] | None = None,
) -> Answer:
    """The whole way: to the sign-in service with a question, and back with its answer."""
    asked_at = client.get(reverse("oidc_authentication_init"), {"next": wants})
    question = dict(parse_qsl(urlsplit(asked_at["Location"]).query))
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "iss": "https://login.test.example/realms/test",
        "aud": "desk",
        "sub": "a1",
        "iat": now,
        "exp": now + timedelta(minutes=5),
        "nonce": question["nonce"],
        "preferred_username": login,
        "name": "Хтось",
        "groups": ["employee", "operator"],
    } | dict(changes or {})
    claims = {name: value for name, value in claims.items() if value is not None}
    service.token = jwt.encode(claims, key or service.key, "RS256", headers={"kid": "k1"})
    answer = client.get(
        reverse("oidc_authentication_callback"), {"code": code, "state": question["state"]}
    )
    client.question = question  # type: ignore[attr-defined]  # for the test of the challenge
    return answer


def is_signed_in(client: Client) -> bool:
    return client.get(reverse("mine")).status_code == 200


def test_somebody_signs_in_and_lands_where_they_wanted(signing_in: SignInService) -> None:
    client = Client()
    answer = sign_in(client, signing_in)
    assert answer["Location"] == "/services/"
    assert is_signed_in(client)
    assert DeskUser.objects.get(login=OPERATOR).groups == ["employee", "operator"]
    assert JournalEntry.objects.filter(action="signed_in", actor=OPERATOR).count() == 1


def test_a_stolen_code_is_worth_nothing_without_the_browser_that_asked(
    signing_in: SignInService,
) -> None:
    """The proof key: the service hears a hash first, and the desk shows the word later."""
    client = Client()
    sign_in(client, signing_in)
    question: dict[str, str] = client.question  # type: ignore[attr-defined]
    word = signing_in.asked["code_verifier"]
    hashed = base64.urlsafe_b64encode(hashlib.sha256(word.encode()).digest()).decode()
    assert question["code_challenge_method"] == "S256"
    assert question["code_challenge"] == hashed.rstrip("=")


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "access-ops"},
        {"aud": None},
        {"iss": "https://login.test.example/realms/master"},
        {"iss": None},
        {"exp": datetime(2020, 1, 1, tzinfo=UTC)},
        {"exp": None},
        {"nonce": "of-another-sign-in"},
        {"nonce": None},
        {"groups": None},
        {"groups": "operator"},
        {"groups": [{"name": "operator"}]},
        {"preferred_username": None},
    ],
    ids=str,
)
def test_a_token_that_is_not_for_us_opens_nothing(
    changes: dict[str, object], signing_in: SignInService
) -> None:
    client = Client()
    sign_in(client, signing_in, changes=changes)
    assert not is_signed_in(client)
    assert not DeskUser.objects.filter(login=OPERATOR).exists()


def test_a_token_signed_by_somebody_else_opens_nothing(signing_in: SignInService) -> None:
    client = Client()
    theirs = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert sign_in(client, signing_in, key=theirs).status_code == 400
    assert not is_signed_in(client)


def test_when_the_sign_in_service_fails_there_is_a_page_and_no_error(
    signing_in: SignInService, settings: Settings
) -> None:
    client = Client()
    assert sign_in(client, signing_in, code="used")["Location"] == "/signed-out/"
    settings.OIDC_OP_TOKEN_ENDPOINT = "http://127.0.0.1:9/token"
    assert sign_in(client, signing_in)["Location"] == "/signed-out/"
    assert "Увійти" in client.get("/signed-out/").content.decode()
    assert not is_signed_in(client)


def test_signing_in_does_not_lead_to_another_site(signing_in: SignInService) -> None:
    for wants in ("https://evil.example/", "//evil.example/", "javascript:alert(1)"):
        assert sign_in(Client(), signing_in, wants=wants)["Location"] == "/"


def test_a_group_without_a_grant_gives_no_rights(signing_in: SignInService) -> None:
    """Somebody who made themselves an operator in Keycloak is still a seller here."""
    client = Client()
    sign_in(client, signing_in, login=SELLER)
    assert is_signed_in(client)
    assert client.get(reverse("journal")).status_code == 403


def test_someone_whom_the_register_does_not_know_sees_nothing(signing_in: SignInService) -> None:
    client = Client()
    sign_in(client, signing_in, login="stranger")
    answer = client.get(reverse("mine"))
    assert answer.status_code == 403
    assert "Ваш обліковий запис не має доступу" in answer.content.decode()


def test_signing_out_ends_the_session_in_both_places(signing_in: SignInService) -> None:
    client = Client()
    sign_in(client, signing_in)
    answer = client.post(reverse("oidc_logout"))
    leads_to = urlsplit(answer["Location"])
    query = dict(parse_qsl(leads_to.query))
    assert leads_to.netloc == "login.test.example"
    assert query["id_token_hint"] == signing_in.token
    assert query["post_logout_redirect_uri"] == "http://testserver/signed-out/"
    assert not is_signed_in(client)
    assert JournalEntry.objects.filter(action="signed_out", actor=OPERATOR).count() == 1


def test_after_a_while_the_desk_asks_the_sign_in_service_again(
    signing_in: SignInService,
) -> None:
    client = Client()
    sign_in(client, signing_in)
    session = client.session
    session["oidc_id_token_expiration"] = 0
    session.save()
    answer = client.get(reverse("services"))
    assert answer.status_code == 302
    assert dict(parse_qsl(urlsplit(answer["Location"]).query))["prompt"] == "none"


# --- files


def table(client: Client, name: str) -> list[dict[str, str]]:
    answer = client.get(reverse("export", args=[name]))
    assert answer.status_code == 200
    assert answer["Cache-Control"] == "no-store"
    text = answer.content.decode()
    assert text.startswith("\ufeff")
    return list(csv.DictReader(io.StringIO(text.removeprefix("\ufeff"))))


def test_the_register_of_access_leaves_as_a_table(busy: World, visit: Visit) -> None:
    rows = table(visit(SECURITY), "access")
    of_the_developer = [
        (row["Сервіс"], row["Роль"], row["Підстава"]) for row in rows if row["Логін"] == DEVELOPER
    ]
    assert ("Код", "розробник") in [row[:2] for row in of_the_developer]
    asked = next(row for row in of_the_developer if row[1] == "адміністратор")
    assert "заявк" in asked[2].lower()
    exported = JournalEntry.objects.get(action="exported")
    assert (exported.actor, exported.subject) == (SECURITY, "access")


def test_every_table_has_rows_and_an_unknown_one_does_not_exist(busy: World, visit: Visit) -> None:
    client = visit(OPERATOR)
    for name in ("access", "deadlines", "costs", "credentials"):
        rows = table(client, name)
        assert rows
        assert all(value != "None" for row in rows for value in row.values())
    assert client.get("/exports/passwords.csv").status_code == 404


@pytest.mark.parametrize("name", ['=HYPERLINK("http://evil.example";"Зарплати")', "+1", "@SUM(A1)"])
def test_a_name_from_the_hr_table_is_not_a_formula(name: str, settled: World, visit: Visit) -> None:
    person = settled.person(DEVELOPER)
    settled.change_hr(person.employee_id, full_name=name)
    settled.sync()
    names = {row["Людина"] for row in table(visit(SECURITY), "access")}
    assert f"'{name}" in names
    assert name not in names


# --- long lists


def in_parts(rows: QuerySet[JournalEntry], **how: Any) -> list[list[object]]:
    """The parts of a list, each as the numbers of its rows, as somebody reads it to the end."""
    parts: list[list[object]] = []
    after = ""
    while not parts or after:
        page = page_of(rows, ["-at"], after, size=5, **how)
        parts.append([one.detail["n"] for one in page.rows])
        after = page.rest
    return parts


def test_paging_shows_every_row_once_even_when_they_share_a_moment(settled: World) -> None:
    for number in range(23):
        record(RUNNER, "tested", "page", settled.now + timedelta(seconds=number // 7), n=number)
    parts = in_parts(JournalEntry.objects.filter(subject="page"))
    assert [number for part in parts for number in part] == list(range(22, -1, -1))
    assert [len(part) for part in parts] == [5, 5, 5, 5, 3]


def test_paging_ends_without_an_empty_page(settled: World) -> None:
    for number in range(10):
        record(RUNNER, "tested", "page", settled.now, n=number)
    parts = in_parts(JournalEntry.objects.filter(subject="page"))
    assert [len(part) for part in parts] == [5, 5]


def test_a_list_that_answers_to_one_of_several_conditions_is_one_list(settled: World) -> None:
    """Every condition is looked up by itself, and a row that meets two of them is still one."""
    for number in range(12):
        actor = RUNNER if number % 2 else settled.actor(OPERATOR)
        subject = "page" if number % 3 else "another"
        record(actor, "tested", subject, settled.now + timedelta(seconds=number), n=number)
    parts = in_parts(JournalEntry.objects.filter(action="tested"),
                     ways=[Q(actor=OPERATOR), Q(subject="page")])  # fmt: skip
    assert parts == [[11, 10, 8, 7, 6], [5, 4, 2, 1, 0]]


def test_a_list_goes_up_by_one_column_and_down_by_another(settled: World) -> None:
    for number in range(9):
        name = ("а", "б", "в")[number % 3]
        record(RUNNER, name, "page", settled.now + timedelta(seconds=number // 6), n=number)
    rows = JournalEntry.objects.filter(subject="page")
    seen: list[object] = []
    after = ""
    while not seen or after:
        page = page_of(rows, ["action", "-at"], after, size=2)
        seen += [one.detail["n"] for one in page.rows]
        after = page.rest
    assert seen == [6, 3, 0, 7, 4, 1, 8, 5, 2]


def test_the_list_goes_on_after_a_row_that_has_left_it(settled: World) -> None:
    """A task is done, a password handed over: the next page starts where the last one ended."""
    for number in range(8):
        record(RUNNER, "tested", "page", settled.now + timedelta(seconds=number), n=number)
    rows = JournalEntry.objects.filter(subject="page")
    after = page_of(rows, ["at"], "", size=3).rest
    without = rows.exclude(pk=after)
    assert [one.detail["n"] for one in page_of(without, ["at"], after, size=3).rows] == [3, 4, 5]


@pytest.mark.parametrize("after", ["x", "-1", "0", "1.5", " ", "9" * 40, "2026-12-24T10:00:00"])
def test_a_page_that_nobody_offered_does_not_exist(after: str, settled: World) -> None:
    with pytest.raises(NotFound, match="Такої сторінки списку немає"):
        page_of(JournalEntry.objects.all(), ["-at"], after)


def test_the_journal_leads_to_its_older_pages(settled: World, visit: Visit) -> None:
    for number in range(60):
        record(RUNNER, "tested", "довгий список", settled.now, n=number)
    client = visit(OPERATOR)
    first = client.get(reverse("journal"), {"q": "довгий список"}).content.decode()
    link = first.split('">Давніші')[0].rsplit('href="', 1)[1].replace("&amp;", "&")
    second = client.get(link).content.decode()
    assert "n: 59" in first
    assert "n: 9<" not in first
    assert "n: 9<" in second
    assert "Давніші" not in second


# --- what every answer carries


def test_no_page_needs_what_its_own_rules_forbid(busy: World, visit: Visit) -> None:
    """The browser is told to run no scripts and to take styles only from our style sheet."""
    client, wrong = visit(OPERATOR), []
    for name in CLOSED:
        answer = client.get(address_of(name))
        if answer.status_code != 200 or not answer["Content-Type"].startswith("text/html"):
            continue
        text = answer.content.decode().lower()
        found = [mark for mark in ("<script", " style=", "<style", " onclick=") if mark in text]
        if found or "default-src 'none'" not in answer["Content-Security-Policy"]:
            wrong.append((name, found))
    assert wrong == []


def test_the_cookies_stay_with_the_browser_and_the_site(
    signing_in: SignInService, settings: Settings
) -> None:
    settings.SESSION_COOKIE_SECURE = settings.CSRF_COOKIE_SECURE = True
    client = Client()
    sign_in(client, signing_in)
    client.get(reverse("mine"))
    for name in ("desk_session", "desk_csrf"):
        cookie = client.cookies[name]
        assert cookie["httponly"], name
        assert cookie["secure"], name
        assert cookie["samesite"] == "Lax", name


def test_a_mistake_of_ours_shows_a_number_and_not_its_insides(
    settled: World, visit: Visit, monkeypatch: pytest.MonkeyPatch
) -> None:
    def breaks(*args: object) -> None:
        raise RuntimeError("password: hunter2")

    monkeypatch.setattr(catalog, "may_see_accounts", breaks)
    client = visit(OWNER)
    client.raise_request_exception = False
    answer = client.get(reverse("service", args=["code"]))
    assert answer.status_code == 500
    text = answer.content.decode()
    assert "hunter2" not in text
    assert answer["X-Request-Id"] in text


def test_a_service_that_does_not_help_is_not_our_mistake(
    settled: World, visit: Visit, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(path: str) -> str:
        raise Unavailable(f"{path}: OpenBao does not answer")

    mine = Envelope.objects.get(person__login=DEVELOPER, service="code")
    client, address = visit(DEVELOPER), reverse("open-envelope", args=[mine.pk])
    with monkeypatch.context() as broken:
        broken.setattr(settled.envelopes, "take", down)
        answer = client.post(address)
    assert answer.status_code == 503
    assert "Спробуйте за хвилину" in answer.content.decode()
    assert "OpenBao" not in answer.content.decode()
    # The password is still there for the second attempt.
    assert client.post(address).status_code == 200


def test_an_answer_is_measured_by_its_route_and_logged_without_its_address(
    settled: World, visit: Visit, caplog: pytest.LogCaptureFixture
) -> None:
    labels = {"route": "person", "status": "2xx"}

    def measured() -> float:
        return REGISTRY.get_sample_value("accessops_page_seconds_count", labels) or 0

    before = measured()
    with caplog.at_level("INFO", logger="accessops.web"):
        answer = visit(OPERATOR).get(reverse("person", args=[SELLER]))
    assert measured() == before + 1
    line = next(one for one in caplog.records if one.getMessage() == "answered")
    assert line.__dict__["route"] == "person"
    assert line.__dict__["login"] == OPERATOR
    assert line.__dict__["trace"] == answer["X-Request-Id"]
    assert SELLER not in str(line.__dict__)
