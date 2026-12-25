"""What operators ask for on the pages and the runner does.

The pages are what the whole company can reach, so their process holds no credential of any
service. It writes an order here; the runner, which nobody can reach, carries it out.
"""

import logging
from datetime import datetime

from django.db import IntegrityError, transaction

from accessops.company import Company
from accessops.ports import Outside, OutsideError, ServiceConnector
from accessops.registers.models import (
    Finding,
    Grant,
    Order,
    OrderKind,
    Person,
    RestoreDrill,
    Rotation,
)
from accessops.usecases import accounts, backups, credentials, people
from accessops.usecases.base import (
    CONSOLE,
    DESK_CHANNEL,
    Actor,
    Busy,
    DeskError,
    NotAllowed,
    NotFound,
    need_operator,
    only_one,
    record,
    tell,
)
from accessops.usecases.controls import Clock, ask_to_run
from accessops.usecases.grants import open_grants

log = logging.getLogger(__name__)


def place(
    actor: Actor, kind: OrderKind, now: datetime, service: str = "", subject: str = ""
) -> Order:
    need_operator(actor)
    try:
        with transaction.atomic():
            order = Order.objects.create(
                kind=kind, service=service, subject=subject, asked_by=actor.login, asked_at=now
            )
    except IntegrityError as error:
        raise DeskError("Це вже доручено, зачекайте на результат.") from error
    record(actor, f"order.{kind.value}", subject or service, now, order=order.pk, service=service)
    return order


def carry_out(company: Company, outside: Outside, clock: Clock) -> int:
    """Do everything that waits, one after another; return how much that was."""
    done = 0
    try:
        with only_one("orders"):
            # Nobody else holds the lock, so one still marked as running belongs to a dead process.
            Order.objects.filter(status=Order.Status.RUNNING).update(
                status=Order.Status.FAILED, finished_at=clock(), result="запуск обірвався"
            )
            waiting = Order.objects.filter(status=Order.Status.WAITING).order_by("asked_at", "id")
            for order in list(waiting):
                done += _carry_out_one(order, company, outside, clock)
    except Busy:
        log.info("another runner has the orders")
    return done


def _carry_out_one(order: Order, company: Company, outside: Outside, clock: Clock) -> bool:
    """Say whether it is over. If not, a duty has the service now, and the order waits on."""
    order.status = Order.Status.RUNNING
    order.save(update_fields=["status"])
    try:
        order.result = _do(order, _who_asked(order, company, clock()), company, outside, clock)
        order.status = Order.Status.DONE
    except Busy:
        # Whatever is ordered takes its lock before it changes anything, so it can begin again.
        # The monitoring says when an order has waited for too long.
        order.status = Order.Status.WAITING
        order.save(update_fields=["status"])
        return False
    except (OutsideError, DeskError) as error:
        order.result, order.status = str(error), Order.Status.FAILED
    except Exception as error:
        # One broken order must not stop the others. It is loud in the log and to who asked.
        log.exception("an order broke", extra={"order": order.pk, "kind": order.kind})
        order.result = f"неочікувана помилка: {type(error).__name__}"
        order.status = Order.Status.FAILED
    order.finished_at = clock()
    order.save(update_fields=["status", "result", "finished_at"])
    if order.status == Order.Status.FAILED:
        what = " ".join(filter(None, [order.get_kind_display(), order.service]))
        reader = DESK_CHANNEL if order.asked_by == CONSOLE.login else order.asked_by
        tell(reader, f"Не вдалося: {what}. {order.result}", order.finished_at)
    return True


def _who_asked(order: Order, company: Company, now: datetime) -> Actor:
    """The operator, if they still are one: an order can wait while the runner is down."""
    if order.asked_by == CONSOLE.login:
        return CONSOLE
    person = Person.objects.filter(login=order.asked_by).first()
    still = (
        person is not None
        and not person.has_left(now)
        and (
            Grant.objects.filter(
                open_grants(now), person=person, service=company.about.sign_in, role="operator"
            ).exists()
        )
    )
    if not still:
        raise NotAllowed("Той, хто доручив, уже не оператор.")
    return Actor(order.asked_by, person, is_operator=True)


def _do(order: Order, actor: Actor, company: Company, outside: Outside, clock: Clock) -> str:
    now = clock()
    match OrderKind(order.kind):
        case OrderKind.CLOSE_FOUND:
            finding = _finding(order.subject)
            connector = outside.services.get(finding.service)
            accounts.close_found_account(actor, company, finding.pk, connector, now)
            result = "доступ закрито"
        case OrderKind.RESET_PASSWORD:
            connector = _connector(outside, order.service)
            accounts.reset_password(
                actor, company, order.service, order.subject, connector, outside.envelopes, now
            )
            result = "новий пароль у конверті"
        case OrderKind.CONFIRM_CLOSURES:
            connector = _connector(outside, order.service)
            outcome = accounts.reconcile(
                actor, company, order.service, connector, outside.envelopes, now, confirmed=True
            )
            _need(not outcome.problem, outcome.problem)
            result = f"змінено записів: {len(outcome.done)}"
        case OrderKind.CONFIRM_LEAVERS:
            synced = people.sync_people(actor, company, outside.hr.rows(), now, confirmed=True)
            ask_to_run(actor, company, "access", now)
            result = synced.summary
        case OrderKind.ROTATE:
            reason = Rotation.Reason.ASKED
            rotation = credentials.rotate(actor, company, order.subject, outside, reason, now)
            _need(rotation.status == Rotation.Status.DONE, rotation.detail)
            result = rotation.detail
        case OrderKind.BACK_UP:
            result = backups.back_up(actor, company, order.service, outside, now).snapshot_id
        case OrderKind.DRILL:
            drill = backups.drill(actor, company, order.service, outside, clock)
            _need(drill.outcome == RestoreDrill.Outcome.PASSED, drill.detail)
            result = f"збіглося таблиць і файлів: {drill.compared}"
    return result


def _need(went_well: bool, problem: str) -> None:
    if not went_well:
        raise DeskError(problem)


def _finding(subject: str) -> Finding:
    finding = Finding.objects.filter(pk=int(subject)).first() if subject.isdigit() else None
    if finding is None:
        raise NotFound("Такої знахідки немає.")
    return finding


def _connector(outside: Outside, service_id: str) -> ServiceConnector:
    connector = outside.services.get(service_id)
    if connector is None:
        raise DeskError("Цей сервіс ведуть руками.")
    return connector
