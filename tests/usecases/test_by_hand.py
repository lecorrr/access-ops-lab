"""Services without an API: the desk says what to do, a person does it and says so, and the next
list exported from the service tells whether that is true."""

from datetime import date, timedelta
from pathlib import Path

import pytest

from accessops.core.access import Account
from accessops.registers.models import AccessStep, ControlRun, Finding, Grant, KnownAccount
from accessops.usecases import by_hand
from accessops.usecases.base import RUNNER, DeskError, NotAllowed, NotFound
from accessops.usecases.register_checks import check_registers
from tests.world import OPERATOR, OWNER, SELLER, World, hr_row


def seller(role: str = "manager", active: bool = True) -> Account:
    return Account("m", SELLER, "mariia.prodazh@test.example", role, active=active)


def import_list(world: World, *listed: Account) -> None:
    by_hand.import_list(world.actor(OPERATOR), world.company, "crm", list(listed), world.now)


def finish_the_only_task(world: World) -> AccessStep:
    task = AccessStep.objects.get(service="crm", status="open")
    return by_hand.finish_task(world.actor(OPERATOR), world.company, task.pk, "", world.now)


def test_work_by_hand_becomes_a_task_and_the_same_task_is_not_opened_twice(
    settled: World,
) -> None:
    operator = settled.actor(OPERATOR)
    for _ in range(2):
        outcome = by_hand.plan(operator, settled.company, "crm", settled.now)
        assert outcome.waiting == 1
    task = AccessStep.objects.get(service="crm")
    assert (task.person.login, task.kind, task.role) == (SELLER, "create", "manager")
    assert task.by_hand


def test_a_finished_task_is_believed_until_the_list_says_otherwise(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    by_hand.plan(operator, settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm")
    by_hand.finish_task(operator, settled.company, task.pk, "запрошено", settled.now)
    assert KnownAccount.objects.get(service="crm").confirmed is False
    assert by_hand.plan(operator, settled.company, "crm", settled.now).waiting == 0

    someone_else = Account("ann", "ann", "ann@else.example", "manager", active=True)
    outcome = by_hand.import_list(operator, settled.company, "crm", [someone_else], settled.now)
    assert (outcome.waiting, outcome.findings) == (1, 1)
    assert any(f"не так: {SELLER}" in text for text in settled.told("#it-desk"))


def test_a_task_that_is_no_longer_needed_is_dropped(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    by_hand.plan(operator, settled.company, "crm", settled.now)
    settled.change_hr("E7", department="ІТ", position="Інженер")
    settled.sync()
    settled.bring_up_to_date()
    by_hand.plan(operator, settled.company, "crm", settled.now)
    assert AccessStep.objects.get(service="crm").status == "dropped"


def test_a_leavers_task_is_urgent(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    seller = Account("m", SELLER, "mariia.prodazh@test.example", "manager", active=True)
    by_hand.import_list(operator, settled.company, "crm", [seller], settled.now)
    settled.change_hr("E7", last_day=date(2026, 12, 22))
    settled.sync()
    settled.bring_up_to_date()
    by_hand.plan(operator, settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm", kind="disable")
    assert task.cause == "left"
    assert task.due_at - task.opened_at == timedelta(hours=2)


@pytest.mark.parametrize(
    ("service", "listed", "message"),
    [
        ("code", [Account("1", "a", "a@x.example", None, active=True)], "читає сама"),
        ("crm", [], "немає жодного запису"),
        ("crm", [Account("1", "a", "a@x.example", "king", active=True)], "немає ролей: king"),
    ],
)
def test_a_list_that_makes_no_sense_is_refused(
    settled: World, service: str, listed: list[Account], message: str
) -> None:
    with pytest.raises(DeskError, match=message):
        by_hand.import_list(settled.actor(OPERATOR), settled.company, service, listed, settled.now)


def test_a_list_waits_for_the_people_it_is_compared_with(empty: None, tmp_path: Path) -> None:
    world = World(tmp_path)
    listed = [Account("1", SELLER, "", "manager", active=True)]
    with pytest.raises(DeskError, match="Кадрову таблицю ще не прочитано"):
        by_hand.import_list(RUNNER, world.company, "crm", listed, world.now)


def test_the_first_list_of_a_new_service_meets_its_standard(settled: World) -> None:
    """A deploy has just brought the service, and no run has opened yet what its standard gives."""
    Grant.objects.filter(service="crm").delete()
    KnownAccount.objects.filter(service="crm").delete()
    AccessStep.objects.filter(service="crm").delete()
    seller = Account(SELLER, SELLER, f"{SELLER}@test.example", "manager", True, settled.now)
    by_hand.import_list(settled.actor(OPERATOR), settled.company, "crm", [seller], settled.now)
    assert not Finding.objects.filter(service="crm", kind=Finding.Kind.NOT_APPROVED).exists()
    assert "crm:manager" in settled.roles(SELLER)


def test_a_new_list_settles_the_old_one_at_once(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    check_registers(RUNNER, settled.company, settled.runbooks, settled.now)
    old = Finding.objects.get(kind="list_old")
    seller = Account("m", SELLER, "", "manager", active=True)
    by_hand.import_list(operator, settled.company, "crm", [seller], settled.now)
    old.refresh_from_db()
    assert old.status == "closed"
    assert ControlRun.objects.get(control="seats").outcome == "asked", "the costs are counted anew"


def test_an_account_made_before_its_owner_was_hired_finds_them(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    early = Account("n", "n.nova", "Nina.Nova@test.example", "manager", active=True)
    outcome = by_hand.import_list(operator, settled.company, "crm", [early], settled.now)
    assert outcome.findings == 1, "nobody knows whose it is"
    settled.hr.people["E9"] = hr_row(9, "Ніна Нова", "Продажі", "Менеджер", "E1")
    settled.sync()
    settled.bring_up_to_date()
    assert KnownAccount.objects.get(login="n.nova").person == settled.person("nina.nova")
    assert by_hand.plan(operator, settled.company, "crm", settled.now).findings == 0


def test_an_account_closed_by_hand_counts_as_closed(settled: World) -> None:
    import_list(settled, seller())
    settled.change_hr("E7", last_day=date(2026, 12, 22))
    settled.sync()
    settled.bring_up_to_date()
    by_hand.plan(settled.actor(OPERATOR), settled.company, "crm", settled.now)
    assert finish_the_only_task(settled).kind == "disable"
    account = KnownAccount.objects.get(service="crm")
    assert (account.active, account.confirmed) == (False, False)
    # The next list still shows it as active, so the work was not done.
    import_list(settled, seller())
    assert any(f"не так: {SELLER}" in text for text in settled.told("#it-desk"))
    assert AccessStep.objects.filter(service="crm", kind="disable", status="open").exists()


def test_a_role_changed_by_hand_counts_as_changed(settled: World) -> None:
    import_list(settled, seller())
    Grant.objects.create(
        person=settled.person(SELLER), service="crm", role="admin", source="standard",
        because="для перевірки", opened_at=settled.now,
        expires_at=settled.now + timedelta(days=1),
    )  # fmt: skip
    by_hand.plan(settled.actor(OPERATOR), settled.company, "crm", settled.now)
    assert finish_the_only_task(settled).kind == "set_role"
    account = KnownAccount.objects.get(service="crm")
    assert (account.role, account.active, account.confirmed) == ("admin", True, False)


def test_a_closed_account_is_opened_again_by_hand(settled: World) -> None:
    import_list(settled, seller(active=False))
    assert finish_the_only_task(settled).kind == "enable"
    assert KnownAccount.objects.get(service="crm").active


def test_an_open_task_follows_the_role_that_is_wanted_now(settled: World) -> None:
    by_hand.plan(settled.actor(OPERATOR), settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm")
    AccessStep.objects.filter(pk=task.pk).update(role="admin")
    by_hand.plan(settled.actor(OPERATOR), settled.company, "crm", settled.now)
    task.refresh_from_db()
    assert (task.role, task.status) == ("manager", "open")


def test_a_task_is_finished_once_and_by_an_operator(settled: World) -> None:
    by_hand.plan(settled.actor(OPERATOR), settled.company, "crm", settled.now)
    task = AccessStep.objects.get(service="crm")
    with pytest.raises(NotAllowed):
        by_hand.finish_task(settled.actor(OWNER), settled.company, task.pk, "", settled.now)
    finish_the_only_task(settled)
    with pytest.raises(NotFound, match="Такого відкритого завдання немає"):
        by_hand.finish_task(settled.actor(OPERATOR), settled.company, task.pk, "", settled.now)
