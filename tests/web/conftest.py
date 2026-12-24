from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.test import Client

from accessops.core.access import Account
from accessops.core.triage import Severity
from accessops.registers.models import DeskUser, Finding, OrderKind
from accessops.usecases import by_hand, findings, incidents, orders, requests
from accessops.usecases.requests import Ask, Wish
from accessops.web import register
from tests.world import (
    DEVELOPER,
    OPERATOR,
    OWNER,
    SECURITY,
    SELLER,
    World,
)

Visit = Callable[[str], Client]

GROUPS = {OPERATOR: ["employee", "operator"], SECURITY: ["employee", "auditor"]}


@pytest.fixture
def visit(settled: World, monkeypatch: pytest.MonkeyPatch) -> Visit:
    """A browser in which somebody has signed in, with the groups the standard gives them."""
    monkeypatch.setattr(register, "now", settled.clock)
    monkeypatch.setattr(register, "envelopes", lambda: settled.envelopes)

    def signed_in(login: str) -> Client:
        groups = GROUPS.get(login, ["employee"])
        user, _ = DeskUser.objects.update_or_create(
            login=login, defaults={"name": login, "groups": groups}
        )
        client = Client()
        client.force_login(user)
        session = client.session
        # The next question to the sign-in service is far away.
        session["oidc_id_token_expiration"] = 4_000_000_000
        session.save()
        return client

    return signed_in


@pytest.fixture
def busy(settled: World) -> World:
    """Something in every table, so that every page has something to show."""
    company, now = settled.company, settled.now
    settled.code.add_by_hand(Account("99", "stranger", "", "admin", active=True))
    settled.run_due()
    owner, seller = settled.actor(OWNER), settled.actor(SELLER)
    operator, security = settled.actor(OPERATOR), settled.actor(SECURITY)

    decided = requests.ask_for_access(
        settled.actor(DEVELOPER), company, DEVELOPER, Ask("code", "admin", 3, "оновити сервер"), now
    )
    requests.decide(owner, company, decided.pk, True, "", now)
    requests.decide(security, company, decided.pk, True, "лише на три дні", now)
    requests.ask_for_access(seller, company, SELLER, Ask("code", "developer", 5, "звіт"), now)
    wish = Wish("Дошка", "малювати схеми", "", "internal", 5, Decimal("20.00"), "USD")
    requests.ask_for_service(seller, company, wish, now)

    def alert(name: str, service: str, severity: Severity) -> incidents.Alert:
        return incidents.Alert(
            name, name, True, severity, service, f"{name}: {service}", "гляньте в журнал", "general"
        )

    incidents.receive(
        company,
        [
            alert("CodeDown", "code", Severity.CRITICAL),
            alert("DiskFull", "", Severity.WARNING),
            alert("Slow", "chat", Severity.INFO),
        ],
        now,
    )
    first, _, third = incidents.troubles()
    incidents.take(operator, first.incident.pk, now)
    incidents.escalate(operator, company, first.incident.pk, "сервер не відповідає", now)
    incidents.close_incident(operator, third.incident.pk, "оновлення індексу", now)

    # The seller is not on the list, so opening their account is still somebody's task.
    crm = [Account("2", "old", "old@else.example", "manager", active=True)]
    by_hand.import_list(operator, company, "crm", crm, now)
    settled.change_hr("E5", last_day=date(2027, 1, 10))
    settled.sync()
    orders.place(operator, OrderKind.ROTATE, now, "code", "code-desk")
    orders.place(operator, OrderKind.DRILL, now, "desk")
    orders.carry_out(company, settled.outside, settled.clock)
    kept = Finding.objects.filter(status="open", kind="unknown_account", service="crm")[0]
    findings.accept(operator, company, kept.pk, "підрядник до кінця року", now)
    settled.now += timedelta(minutes=1)
    return settled
