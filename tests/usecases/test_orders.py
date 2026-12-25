"""The pages write orders; only the runner reaches the services."""

import pytest

from accessops.core.access import Account
from accessops.registers.models import Finding, Grant, Notice, Order, OrderKind
from accessops.usecases import orders
from accessops.usecases.base import CONSOLE, DESK_CHANNEL, DeskError, NotAllowed, lock_key
from accessops.usecases.people import SyncRefused
from tests.world import DEVELOPER, OPERATOR, SECURITY, SELLER, World, another_connection


def place(world: World, kind: OrderKind, service: str = "", subject: str = "") -> Order:
    return orders.place(world.actor(OPERATOR), kind, world.now, service, subject)


def carry_out(world: World) -> int:
    return orders.carry_out(world.company, world.outside, world.clock)


def test_only_an_operator_gives_orders(settled: World) -> None:
    for login in (DEVELOPER, SECURITY):  # the second one is an auditor
        with pytest.raises(NotAllowed, match="лише оператор"):
            orders.place(settled.actor(login), OrderKind.BACK_UP, settled.now, "code")


def test_the_same_order_is_not_given_twice_while_it_waits(settled: World) -> None:
    place(settled, OrderKind.BACK_UP, "code")
    with pytest.raises(DeskError, match="вже доручено"):
        place(settled, OrderKind.BACK_UP, "code")
    assert carry_out(settled) == 1
    place(settled, OrderKind.BACK_UP, "code")


def test_a_found_account_is_closed_by_the_runner(settled: World) -> None:
    settled.code.add_by_hand(Account("x9", "backdoor", "", "admin", active=True))
    settled.reconcile("code")
    finding = Finding.objects.get(subject="backdoor")
    order = place(settled, OrderKind.CLOSE_FOUND, "code", str(finding.pk))
    assert settled.code.account("backdoor").active  # the page itself has changed nothing
    carry_out(settled)
    order.refresh_from_db()
    finding.refresh_from_db()
    assert not settled.code.account("backdoor").active
    assert (order.status, finding.status, finding.decided_by) == ("done", "closed", OPERATOR)


def test_a_new_password_goes_into_an_envelope_and_not_into_the_answer(settled: World) -> None:
    order = place(settled, OrderKind.RESET_PASSWORD, "code", DEVELOPER)
    carry_out(settled)
    order.refresh_from_db()
    password = settled.code.passwords[settled.code.account(DEVELOPER).external_id]
    assert order.status == "done"
    assert password not in order.result
    assert settled.envelopes.take(f"{DEVELOPER}/code") == password


def test_the_console_can_order_when_no_operator_can_sign_in(settled: World) -> None:
    orders.place(CONSOLE, OrderKind.RESET_PASSWORD, settled.now, "login", OPERATOR)
    carry_out(settled)
    assert Order.objects.get().status == "done"
    assert settled.journal("account.password_reset") == [OPERATOR]

    orders.place(CONSOLE, OrderKind.RESET_PASSWORD, settled.now, "login", "nobody.here")
    carry_out(settled)
    # The console has no messages of its own to read.
    assert any("Активного запису" in text for text in settled.told(DESK_CHANNEL))


def test_held_closures_happen_once_an_operator_confirms_them(settled: World) -> None:
    Grant.objects.filter(service="code").update(
        closed_at=settled.now, closed_because="у стандарті прибрали доступ"
    )
    assert settled.reconcile("code").held_back == 3
    order = place(settled, OrderKind.CONFIRM_CLOSURES, "code")
    carry_out(settled)
    order.refresh_from_db()
    assert (order.status, order.result) == ("done", "змінено записів: 3")
    assert not settled.code.account(DEVELOPER).active
    assert Finding.objects.get(kind="closures_held").status == "closed"


def test_an_hr_table_that_loses_many_people_is_taken_only_by_order(settled: World) -> None:
    for employee in ("E4", "E5", "E7"):
        del settled.hr.people[employee]
    with pytest.raises(SyncRefused, match="одразу втратили б 3 з 7"):
        settled.sync()
    place(settled, OrderKind.CONFIRM_LEAVERS)
    carry_out(settled)
    settled.run_due()  # the access control was asked for by the order
    assert not settled.code.account(DEVELOPER).active


def test_a_failure_is_told_to_who_asked(settled: World) -> None:
    settled.code.is_down = True
    order = place(settled, OrderKind.RESET_PASSWORD, "code", DEVELOPER)
    carry_out(settled)
    order.refresh_from_db()
    assert (order.status, order.result) == ("failed", "the service does not answer")
    assert "Не вдалося: видати новий пароль code" in Notice.objects.filter(to=OPERATOR)[0].text


def test_a_bug_in_one_order_does_not_stop_the_next(settled: World) -> None:
    broken = place(settled, OrderKind.ROTATE, "code", "code-desk")
    good = place(settled, OrderKind.BACK_UP, "code")
    settled.secrets.read = lambda path: 1 / 0  # type: ignore[method-assign, assignment, return-value]  # a bug
    assert carry_out(settled) == 2
    broken.refresh_from_db()
    good.refresh_from_db()
    assert (broken.status, broken.result) == ("failed", "неочікувана помилка: ZeroDivisionError")
    assert good.status == "done"


def test_an_order_of_somebody_who_is_no_longer_an_operator_is_not_carried_out(
    settled: World,
) -> None:
    order = place(settled, OrderKind.RESET_PASSWORD, "crm", SELLER)
    settled.person(OPERATOR).grants.filter(role="operator").update(
        closed_at=settled.now, closed_because="змінилася посада"
    )
    carry_out(settled)
    order.refresh_from_db()
    assert (order.status, order.result) == ("failed", "Той, хто доручив, уже не оператор.")


def test_an_order_cut_off_by_a_crash_is_closed_by_the_next_run(settled: World) -> None:
    order = place(settled, OrderKind.BACK_UP, "code")
    Order.objects.filter(pk=order.pk).update(status="running")
    assert carry_out(settled) == 0
    order.refresh_from_db()
    assert (order.status, order.result) == ("failed", "запуск обірвався")


@pytest.mark.parametrize(
    ("kind", "lock"),
    [
        (OrderKind.CLOSE_FOUND, "accounts code"),
        (OrderKind.RESET_PASSWORD, "accounts code"),
        (OrderKind.CONFIRM_CLOSURES, "accounts code"),
        (OrderKind.ROTATE, "accounts code"),
        (OrderKind.BACK_UP, "backup code"),
        (OrderKind.DRILL, "restore drill"),
    ],
)
def test_an_order_waits_for_a_duty_that_has_the_service_and_holds_up_no_other(
    settled: World, kind: OrderKind, lock: str
) -> None:
    """With two thousand people a check of the service takes a while, every half hour."""
    settled.code.add_by_hand(Account("x9", "backdoor", "", "admin", active=True))
    settled.reconcile("code")
    place(settled, OrderKind.BACK_UP, "code")
    carry_out(settled)
    subject = {
        OrderKind.CLOSE_FOUND: str(Finding.objects.get(subject="backdoor").pk),
        OrderKind.RESET_PASSWORD: DEVELOPER,
        OrderKind.ROTATE: "code-desk",
    }
    order = place(settled, kind, "code", subject.get(kind, ""))
    other = place(settled, OrderKind.RESET_PASSWORD, "login", OPERATOR)
    with another_connection() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [lock_key(lock)])
        assert carry_out(settled) == 1
        order.refresh_from_db()
        other.refresh_from_db()
        assert (order.status, order.result, other.status) == ("waiting", "", "done")
        cursor.execute("SELECT pg_advisory_unlock(%s)", [lock_key(lock)])
    assert not Notice.objects.filter(text__startswith="Не вдалося")
    assert carry_out(settled) == 1
    order.refresh_from_db()
    assert order.status == "done"


@pytest.mark.parametrize(
    ("kind", "service", "subject", "answer"),
    [
        (OrderKind.CLOSE_FOUND, "code", "nonsense", "Такої знахідки немає."),
        (OrderKind.RESET_PASSWORD, "crm", SELLER, "Цей сервіс ведуть руками."),
        (OrderKind.ROTATE, "crm", "crm-shared", "змінює людина"),
        (OrderKind.DRILL, "chat", "", "копії не передбачено"),
        (OrderKind.DRILL, "code", "", "жодної копії"),
    ],
)
def test_an_order_that_makes_no_sense_says_why(
    settled: World, kind: OrderKind, service: str, subject: str, answer: str
) -> None:
    order = place(settled, kind, service, subject)
    carry_out(settled)
    order.refresh_from_db()
    assert order.status == "failed"
    assert answer in order.result


def test_backup_drill_and_rotation_on_demand(settled: World) -> None:
    for kind, service, subject in [
        (OrderKind.BACK_UP, "code", ""),
        (OrderKind.DRILL, "code", ""),
        (OrderKind.ROTATE, "code", "code-desk"),
        (OrderKind.CONFIRM_CLOSURES, "code", ""),
        (OrderKind.CONFIRM_LEAVERS, "", ""),
    ]:
        place(settled, kind, service, subject)
    assert carry_out(settled) == 5
    assert set(Order.objects.values_list("status", flat=True)) == {"done"}
