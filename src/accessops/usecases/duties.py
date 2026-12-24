"""What each regular duty of `company/controls.yaml` does. One function per control."""

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from accessops.company import BY_HAND, Company, Runbook
from accessops.core.rotation import Why
from accessops.ports import Outside, OutsideError
from accessops.registers.models import Deadline, RestoreDrill, Rotation, SeatCount
from accessops.usecases import (
    accounts,
    backups,
    by_hand,
    credentials,
    grants,
    incidents,
    people,
    register_checks,
    reviews,
    upkeep,
)
from accessops.usecases.base import RUNNER, DeskError
from accessops.usecases.controls import Clock, Duty, Result, ask_to_run


def duties(
    company: Company, runbooks: Mapping[str, Runbook], outside: Outside, clock: Clock
) -> dict[str, Duty]:
    """The duty behind every control; a control without one, or the other way round, is an error."""
    table: dict[str, Callable[[Company, Outside, Clock], Result]] = {
        "people": check_people,
        "access": check_access,
        "renewals": check_renewals,
        "credentials": check_credentials,
        "rotation": rotate_credentials,
        "backup": back_up,
        "backup-check": check_backups,
        "restore-drill": drill,
        "seats": audit_seats,
        "review": open_reviews,
        "registers": partial(check_registers, runbooks),
        "handover": hand_over,
    }
    listed = {control.id for control in company.controls}
    if listed != table.keys():
        different = ", ".join(sorted(listed ^ table.keys()))
        raise DeskError(f"controls.yaml and the code disagree about: {different}")
    return {name: partial(duty, company, outside, clock) for name, duty in table.items()}


def _failures(problems: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(f"{name}: {problem}" for name, problem in problems.items())


def check_people(company: Company, outside: Outside, clock: Clock) -> Result:
    result = people.sync_people(RUNNER, company, outside.hr.rows(), clock())
    if result.joined or result.changed or result.leaving or result.staying:
        # Access follows people without waiting for its own turn.
        ask_to_run(RUNNER, company, "access", clock())
    return Result(
        result.summary,
        evidence={
            "joined": result.joined,
            "changed": result.changed,
            "leaving": result.leaving,
            "staying": result.staying,
        },
    )


def check_access(company: Company, outside: Outside, clock: Clock) -> Result:
    counts = grants.bring_up_to_date(RUNNER, company, clock())
    outcomes: list[accounts.Outcome] = []
    unreachable: dict[str, str] = {}
    for service in company.services:
        if not service.roles:
            continue
        try:
            if service.by_hand:
                outcome = by_hand.plan(RUNNER, company, service.id, clock())
            else:
                outcome = accounts.reconcile(
                    RUNNER, company, service.id, outside.services[service.id],
                    outside.envelopes, clock(),
                )  # fmt: skip
        except (OutsideError, DeskError) as error:
            # A service that is down must not keep a leaver's access open in the others.
            unreachable[service.id] = str(error)
        else:
            outcomes.append(outcome)
    changed = sum(len(outcome.done) for outcome in outcomes)
    failed = {one.service: one.problem for one in outcomes if one.problem}
    waiting = sum(one.waiting + one.held_back + len(one.no_room) + one.findings for one in outcomes)
    return Result(
        f"змінено записів: {changed}, чекає на людину: {waiting}, не вдалося: "
        f"{len(unreachable) + len(failed)}",
        needs_a_person=any(outcome.needs_a_person for outcome in outcomes),
        failed=_failures(unreachable | failed),
        evidence={
            "grants": counts,
            "services": {one.service: _seen(one) for one in outcomes},
        },
    )


def _seen(outcome: accounts.Outcome) -> dict[str, Any]:
    return {
        "done": outcome.done,
        "waiting": outcome.waiting,
        "held_back": outcome.held_back,
        "no_room": len(outcome.no_room),
        "findings": outcome.findings,
    }


def check_renewals(company: Company, outside: Outside, clock: Clock) -> Result:
    deadlines = upkeep.collect_deadlines(
        RUNNER, company, outside.certificates, outside.domains, clock()
    )
    sent = upkeep.remind(RUNNER, company, clock())
    troubled = [f"{one.subject}: {one.problem}" for one in deadlines if one.problem]
    return Result(
        f"стежимо за {len(deadlines)} строками, нагадувань: {sent}, "
        f"не прочитано або з помилкою: {len(troubled)}",
        needs_a_person=bool(troubled or sent),
        evidence={
            "ends_at": {_name(one): one.ends_at.isoformat() for one in deadlines if one.ends_at},
            "problems": troubled,
        },
    )


def _name(deadline: Deadline) -> str:
    return f"{deadline.kind} {deadline.subject}"


def check_credentials(company: Company, outside: Outside, clock: Clock) -> Result:
    waiting = credentials.report_due(RUNNER, company, clock())
    due = [state for state in credentials.states(company, clock()) if state.due]
    known_outside = [
        state.credential.id
        for state in due
        if state.credential.rotates != BY_HAND and state.due and state.due.why is Why.SOMEONE_LEFT
    ]
    if known_outside:
        ask_to_run(RUNNER, company, "rotation", clock())
    return Result(
        f"час змінити: {len(due)}, з них руками: {waiting}",
        needs_a_person=bool(waiting),
        evidence={
            "due": {one.credential.id: credentials.explain(one.due) for one in due if one.due},
            "rotating_now": known_outside,
        },
    )


def rotate_credentials(company: Company, outside: Outside, clock: Clock) -> Result:
    done, problems = [], {}
    for state in credentials.states(company, clock()):
        if state.due is None or state.credential.rotates == BY_HAND:
            continue
        name = state.credential.id
        try:
            rotation = credentials.rotate(
                RUNNER, company, name, outside, state.due.why.value, clock()
            )
        except DeskError as error:
            problems[name] = str(error)
            continue
        if rotation.status == Rotation.Status.DONE:
            done.append(name)
        else:
            problems[name] = rotation.detail
    return Result(
        f"змінено: {len(done)}, не вдалося: {len(problems)}",
        failed=_failures(problems),
        evidence={"rotated": done},
    )


def back_up(company: Company, outside: Outside, clock: Clock) -> Result:
    taken, problems = {}, {}
    for service in company.services:
        if service.backup is None:
            continue
        try:
            snapshot = backups.back_up(RUNNER, company, service.id, outside, clock())
        except (OutsideError, DeskError) as error:
            problems[service.id] = str(error)
        else:
            taken[service.id] = {"snapshot": snapshot.snapshot_id, "bytes": snapshot.size_bytes}
    return Result(
        f"скопійовано сервісів: {len(taken)}, не вдалося: {len(problems)}",
        failed=_failures(problems),
        evidence={"snapshots": taken},
    )


def check_backups(company: Company, outside: Outside, clock: Clock) -> Result:
    states = backups.check_backups(RUNNER, company, outside.vault, clock())
    problems = {state.service: state.problem for state in states if state.problem}
    return Result(
        f"копій: {len(states)}, із проблемами: {len(problems)}",
        needs_a_person=bool(problems),
        evidence={
            "problems": problems,
            "taken_at": {one.service: one.taken_at.isoformat() for one in states if one.taken_at},
        },
    )


def drill(company: Company, outside: Outside, clock: Clock) -> Result:
    service_id = backups.choose_drill(company)
    if service_id is None:
        return Result("немає чого відновлювати")
    done = backups.drill(RUNNER, company, service_id, outside, clock)
    minutes = _minutes(done)
    took = f"{minutes:.1f}".replace(".", ",")
    passed = done.outcome == RestoreDrill.Outcome.PASSED
    slow = minutes > done.promised_minutes
    text = f"збіглося таблиць і файлів: {done.compared}" if passed else done.detail
    return Result(
        f"{company.service(service_id).name}: {text}, {took} хв із {done.promised_minutes}",
        needs_a_person=not passed or slow,
        evidence={"service": service_id, "snapshot": done.snapshot, "compared": done.compared},
    )


def _minutes(done: RestoreDrill) -> float:
    if done.finished_at is None:
        return 0.0
    return (done.finished_at - done.started_at).total_seconds() / 60


def audit_seats(company: Company, outside: Outside, clock: Clock) -> Result:
    counts = upkeep.audit_seats(RUNNER, company, clock())
    monthly, saving = upkeep.total(counts, company)
    over = [count.service for count in counts if _over(count)]
    unseen = [count.service for count in counts if count.used is None]
    return Result(
        f"{monthly} на місяць, можна заощадити {saving}"
        + (f"; список користувачів ще не звіряли: {len(unseen)}" if unseen else ""),
        needs_a_person=bool(over or saving.amount),
        evidence={
            "services": {
                one.service: {"bought": one.bought, "used": one.used, "idle": one.idle}
                for one in counts
            },
            "over": over,
            "unseen": unseen,
        },
    )


def _over(count: SeatCount) -> bool:
    return count.bought is not None and count.used is not None and count.used > count.bought


def open_reviews(company: Company, outside: Outside, clock: Clock) -> Result:
    opened = reviews.open_reviews(RUNNER, company, clock())
    return Result(
        f"відкрито переглядів: {len(opened)}",
        needs_a_person=bool(opened),
        evidence={"services": [review.service for review in opened]},
    )


def check_registers(
    runbooks: Mapping[str, Runbook], company: Company, outside: Outside, clock: Clock
) -> Result:
    waiting = register_checks.check_registers(RUNNER, company, runbooks, clock())
    lost = register_checks.dangling(company)
    return Result(
        f"знахідок без рішення: {waiting}",
        needs_a_person=bool(waiting or lost),
        evidence={"dangling": lost},
    )


def hand_over(company: Company, outside: Outside, clock: Clock) -> Result:
    state = incidents.hand_over(RUNNER, company, clock())
    parts: Sequence[tuple[str, int]] = (
        ("інцидентів", len(state.incidents)),
        ("заявок", len(state.requests)),
        ("завдань", len(state.tasks)),
        ("знахідок", len(state.findings)),
        ("строків", len(state.deadlines)),
        ("невдалих перевірок", len(state.troubled)),
    )
    return Result(
        "нічого відкритого"
        if state.is_quiet
        else ", ".join(f"{name}: {count}" for name, count in parts if count),
        evidence=dict(parts),
    )
