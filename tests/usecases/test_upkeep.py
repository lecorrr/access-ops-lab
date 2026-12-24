"""Things that run out, and seats that cost money while nobody uses them."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from accessops.core.access import Account
from accessops.ports import CertificateFacts
from accessops.registers.models import AccessStep, Deadline, Finding, SeatCount
from accessops.usecases import by_hand, upkeep
from tests.world import DEPUTY, DEVELOPER, OPERATOR, OWNER, SELLER, World


def collect(world: World) -> dict[str, Deadline]:
    upkeep.collect_deadlines(
        world.actor(OPERATOR), world.company, world.certificates, world.domains, world.now
    )
    return {deadline.subject: deadline for deadline in Deadline.objects.all()}


def remind(world: World) -> int:
    return upkeep.remind(world.actor(OPERATOR), world.company, world.now)


def test_dates_come_from_the_register_the_server_and_the_registry(settled: World) -> None:
    found = collect(settled)
    assert found["CRM"].ends_at == datetime(2027, 1, 19, 22, 0, tzinfo=UTC)  # midnight in Kyiv
    assert found["test.example"].ends_at == settled.now + timedelta(days=200)
    assert found["www.test.example"].ends_at == settled.now + timedelta(days=60)


def test_a_server_that_does_not_answer_keeps_the_date_that_is_known(settled: World) -> None:
    ends_at = collect(settled)["www.test.example"].ends_at
    del settled.certificates.facts["www.test.example"]
    deadline = collect(settled)["www.test.example"]
    assert deadline.ends_at == ends_at
    assert "does not answer" in deadline.problem


def test_a_domain_the_registry_does_not_know_is_a_problem(settled: World) -> None:
    del settled.domains.ends["test.example"]
    deadline = collect(settled)["test.example"]
    assert deadline.ends_at is None
    assert "the registry does not know test.example" in deadline.problem


def test_a_certificate_with_a_wrong_name_is_a_problem_although_it_is_not_old(
    settled: World,
) -> None:
    settled.certificates.facts["www.test.example"] = CertificateFacts(
        settled.now + timedelta(days=60), "Test CA", "ім'я не збігається"
    )
    assert collect(settled)["www.test.example"].problem == "ім'я не збігається"


def test_what_left_the_register_is_no_longer_watched(settled: World) -> None:
    Deadline.objects.create(
        kind="domain", subject="old.example", owner=OPERATOR, deputy=DEPUTY,
        ends_at=settled.now, checked_at=settled.now,
    )  # fmt: skip
    assert "old.example" not in collect(settled)


def test_more_people_hear_about_it_as_the_end_gets_closer(settled: World) -> None:
    settled.domains.ends["test.example"] = datetime(2027, 1, 30, 12, 0, tzinfo=UTC)
    heard: list[tuple[str, set[str]]] = []
    for day in (1, 17, 24, 29):
        settled.now = datetime(2027, 1, day, 8, 0, tzinfo=UTC)
        collect(settled)
        remind(settled)
        assert remind(settled) == 0  # the second run of the same day says nothing
        to = {who for who in (OPERATOR, DEPUTY, "#it-desk") if _about_domain(settled, who, day)}
        heard.append((f"{30 - day} days", to))
    assert heard == [
        ("29 days", {OPERATOR}),
        ("13 days", {OPERATOR}),
        ("6 days", {OPERATOR, DEPUTY}),
        ("1 days", {OPERATOR, DEPUTY, "#it-desk"}),
    ]


def _about_domain(world: World, to: str, day: int) -> bool:
    return any(
        text.startswith("Домен «test.example»") and f"через {30 - day} дн." in text
        for text in world.told(to)
    )


def test_a_renewal_starts_the_reminders_anew(settled: World) -> None:
    settled.domains.ends["test.example"] = settled.now + timedelta(days=5)
    collect(settled)
    assert remind(settled) == 2  # the domain, and the CRM that renews in 28 days
    settled.domains.ends["test.example"] = settled.now + timedelta(days=370)
    collect(settled)
    settled.later(days=366)
    collect(settled)
    assert any("через 4 дн." in text for text in told_after(settled))


def told_after(world: World) -> list[str]:
    remind(world)
    return world.told(OPERATOR)


def test_a_subscription_that_renews_itself_is_worth_a_question(settled: World) -> None:
    collect(settled)
    remind(settled)
    text = settled.told(OWNER)[-1]
    assert text == (
        "Підписка «CRM» закінчується через 28 дн., 20.01.2027. "
        "Продовжиться сама: перевірте, чи вона ще потрібна і чи чинна картка."
    )


# --- seats


@pytest.fixture
def crm_list(settled: World) -> World:
    seen = settled.now - timedelta(days=60)
    listed = [
        Account("1", SELLER, "mariia.prodazh@test.example", "manager", True, settled.now),
        Account("2", DEVELOPER, "petro.rozrobnyk@test.example", "manager", True, seen),
    ]
    by_hand.import_list(settled.actor(OPERATOR), settled.company, "crm", listed, settled.now)
    return settled


def test_the_audit_counts_free_and_idle_seats_in_the_companys_currency(crm_list: World) -> None:
    counts = upkeep.audit_seats(crm_list.actor(OPERATOR), crm_list.company, crm_list.now)
    count = counts[0]
    assert (count.bought, count.used, count.idle) == (3, 2, 1)
    # Three seats at 10 dollars and 40 hryvnias to the dollar; one is free, one is idle.
    assert (count.monthly, count.saving) == (Decimal("1200.00"), Decimal("800.00"))
    assert DEVELOPER in crm_list.told(OWNER)[-1]
    monthly, saving = upkeep.total(counts, crm_list.company)
    assert (str(monthly.amount), str(saving.amount)) == ("1200.00", "800.00")


def test_more_people_than_seats_is_a_finding(settled: World) -> None:
    listed = [
        Account(str(number), f"user{number}", f"user{number}@test.example", "manager", True)
        for number in range(4)
    ]
    operator = settled.actor(OPERATOR)
    by_hand.import_list(operator, settled.company, "crm", listed, settled.now)
    upkeep.audit_seats(operator, settled.company, settled.now)
    assert Finding.objects.get(kind="seats_over").detail == "«CRM»: 4 людей на 3 місць."
    assert SeatCount.objects.get().saving == 0


def test_a_user_list_nobody_has_seen_promises_no_savings(settled: World) -> None:
    """What people said they did by hand is not the list: the free seats may be taken."""
    operator = settled.actor(OPERATOR)
    by_hand.plan(operator, settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm", status="open", person__login=SELLER)
    by_hand.finish_task(operator, settled.company, task.pk, "", settled.now)
    (count,) = upkeep.audit_seats(operator, settled.company, settled.now)
    assert count.used is None
    assert (count.idle, count.saving) == (0, Decimal(0))
    assert count.monthly == Decimal("1200.00"), "the price is known from the contract"


def test_a_list_without_sign_in_times_accuses_nobody(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    listed = [Account("1", SELLER, "mariia.prodazh@test.example", "manager", active=True)]
    by_hand.import_list(operator, settled.company, "crm", listed, settled.now)
    settled.later(days=100)
    assert upkeep.audit_seats(operator, settled.company, settled.now)[0].idle == 0
