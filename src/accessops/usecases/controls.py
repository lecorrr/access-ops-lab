"""The regular duties: what is due, who runs it, and what every run leaves behind."""

import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from accessops.company import Company, Control
from accessops.ports import OutsideError
from accessops.registers.models import ControlRun, ControlRunOutcome
from accessops.usecases.base import (
    RUNNER,
    Actor,
    Busy,
    DeskError,
    NotFound,
    need_operator,
    only_one,
    record,
)

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]
ATTEMPTS = 3
RETRY_AFTER = timedelta(minutes=5)
DONE = (ControlRun.Outcome.PASSED, ControlRun.Outcome.ATTENTION)
FINISHED = (*DONE, ControlRun.Outcome.FAILED)


@dataclass(frozen=True, slots=True)
class Result:
    """What one run found. `failed` lists what could not be checked at all."""

    summary: str
    needs_a_person: bool = False
    failed: tuple[str, ...] = ()
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @property
    def outcome(self) -> ControlRunOutcome:
        if self.failed:
            return ControlRun.Outcome.FAILED
        return ControlRun.Outcome.ATTENTION if self.needs_a_person else ControlRun.Outcome.PASSED


Duty = Callable[[], Result]


def ask_to_run(actor: Actor, company: Company, control_id: str, now: datetime) -> ControlRun:
    """Ask the runner to do a duty now. Asking twice while it waits changes nothing."""
    need_operator(actor)
    if control_id not in {control.id for control in company.controls}:
        raise NotFound("Такої перевірки немає в реєстрі.")
    run, created = ControlRun.objects.get_or_create(
        control=control_id,
        outcome=ControlRun.Outcome.ASKED,
        defaults={"started_at": now, "started_by": actor.login},
    )
    if created and actor != RUNNER:
        record(actor, "control.asked", control_id, now)
    return run


def run_due(company: Company, duties: Mapping[str, Duty], clock: Clock) -> int:
    """Do everything that is due now, in the order of the register; return how much that was."""
    ran = 0
    for control in company.controls:
        try:
            with only_one(f"control {control.id}"):
                run = _claim(company, control, clock())
                if run is not None:
                    _execute(run, duties[control.id], clock)
                    ran += 1
        except Busy:
            log.info("another runner has it", extra={"control": control.id})
    return ran


def _claim(company: Company, control: Control, now: datetime) -> ControlRun | None:
    """Take the next run of this control, if there is one. The caller holds the control's lock."""
    runs = ControlRun.objects.filter(control=control.id)
    # Nobody else holds the lock, so a run that still counts as running belongs to a dead process.
    runs.filter(outcome=ControlRun.Outcome.RUNNING).update(
        outcome=ControlRun.Outcome.FAILED, finished_at=now, summary="запуск обірвався"
    )
    slot = control.when.latest_slot(now, company.about.week)
    asked = runs.filter(outcome=ControlRun.Outcome.ASKED).first()
    if asked is not None:
        return _start(asked, now)
    run, created = ControlRun.objects.get_or_create(
        control=control.id,
        slot=slot,
        defaults={"started_at": now, "started_by": RUNNER.login},
    )
    if created:
        return run
    if run.outcome != ControlRun.Outcome.FAILED or run.attempts >= ATTEMPTS:
        return None
    if run.finished_at is not None and now - run.finished_at < RETRY_AFTER:
        return None
    run.attempts += 1
    return _start(run, now)


def _start(run: ControlRun, now: datetime) -> ControlRun:
    run.outcome = ControlRun.Outcome.RUNNING
    run.started_at = now
    run.finished_at = None
    run.save(update_fields=["outcome", "started_at", "finished_at", "attempts"])
    return run


def _execute(run: ControlRun, duty: Duty, clock: Clock) -> None:
    try:
        result = duty()
    except (OutsideError, DeskError) as error:
        result = Result(str(error), failed=(str(error),))
    except Exception as error:
        # One broken duty must not stop the others. It is loud here, in the log and in an alert.
        log.exception("a duty broke", extra={"control": run.control})
        name = type(error).__name__
        result = Result(f"неочікувана помилка: {name}", failed=(name,))
    run.finished_at = clock()
    run.outcome = result.outcome
    run.summary = result.summary
    run.evidence = {**result.evidence, **({"failed": list(result.failed)} if result.failed else {})}
    run.save(update_fields=["finished_at", "outcome", "summary", "evidence"])
    log.info(
        "a duty is done",
        extra={"control": run.control, "outcome": run.outcome, "summary": run.summary},
    )


@dataclass(frozen=True, slots=True)
class Standing:
    """How one control is doing, for the page and for the monitoring."""

    control: Control
    last: ControlRun | None  # the last one that finished
    done_at: datetime | None  # when it last did its job
    overdue: bool


def last_runs(company: Company, outcomes: Collection[ControlRunOutcome]) -> dict[str, ControlRun]:
    """The last run of each control that ended in one of these ways, without its evidence.

    One look into the index for every control. The usual DISTINCT ON reads the whole history,
    and that is seventeen thousand runs a year for a single control.
    """
    runs = ControlRun.objects.filter(outcome__in=outcomes).defer("evidence")
    first, *others = (
        runs.filter(control=control.id).order_by("-started_at", "-id")[:1]
        for control in company.controls
    )
    return {run.control: run for run in first.union(*others, all=True)}


def standings(company: Company, now: datetime) -> list[Standing]:
    done = last_runs(company, DONE)
    last = last_runs(company, FINISHED)
    result = []
    for control in company.controls:
        # The slot that has had all the time it may take.
        slot = control.when.latest_slot(now - control.late_after, company.about.week)
        done_at = done[control.id].finished_at if control.id in done else None
        overdue = done_at is None or done_at < slot
        result.append(Standing(control, last.get(control.id), done_at, overdue))
    return result
