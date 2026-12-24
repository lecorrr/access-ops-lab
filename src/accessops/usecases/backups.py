"""Copies, the daily look at them, and restores that prove they are worth something."""

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import transaction
from django.db.models import Max

from accessops.company import Company, Service
from accessops.core.backups import Mismatch, Snapshot, differences, judge, next_to_drill
from accessops.files import checksums
from accessops.ports import NotThere, Outside, OutsideError, Vault
from accessops.registers.models import BackupState, RestoreDrill
from accessops.usecases.base import (
    DESK_CHANNEL,
    RUNNER,
    Actor,
    DeskError,
    NotFound,
    need_operator,
    only_one,
    record,
    service_of,
    tell_all,
)
from accessops.usecases.controls import ask_to_run

MANIFEST = "manifest.json"
UNREADABLE = "сховище не пройшло перевірку"


def back_up(
    actor: Actor, company: Company, service_id: str, outside: Outside, now: datetime
) -> Snapshot:
    """Copy one service together with a list of what is inside, as it was at that moment."""
    need_operator(actor)
    service = service_of(company, service_id)
    if service.backup is None:
        raise DeskError(f"Для «{service.name}» копії не передбачено.")
    with (
        only_one(f"backup {service.id}"),
        TemporaryDirectory(dir=outside.working_folder, prefix="backup-") as temporary,
    ):
        folder = Path(temporary) / service.id
        manifest: dict[str, dict[str, dict[str, str]]] = {"databases": {}, "files": {}}
        for name in service.backup.databases:
            target = _made(folder / "databases")
            manifest["databases"][name] = outside.dumper.dump_database(name, target)
        for name in service.backup.files:
            target = _made(folder / "files" / name)
            manifest["files"][name] = outside.dumper.copy_files(name, target)
        (folder / MANIFEST).write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        snapshot = outside.vault.store(folder, service.id)
    record(
        actor, "backup.taken", service.id, now,
        snapshot=snapshot.snapshot_id, size_bytes=snapshot.size_bytes,
    )  # fmt: skip
    _look_again(company, service, outside.vault, now)
    return snapshot


def _look_again(company: Company, service: Service, vault: Vault, now: datetime) -> None:
    """The pages and the monitoring learn of a new copy now and not from tomorrow's check.

    Whether the whole repository can be read takes long to find out. A bad verdict about that
    stays until it is checked again, and this asks for it.
    """
    known = BackupState.objects.filter(service=service.id).first()
    unreadable = known.problem if known and known.problem.startswith(UNREADABLE) else ""
    _check_one(company, service, vault, unreadable, now)
    if unreadable:
        ask_to_run(RUNNER, company, "backup-check", now)


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def check_backups(actor: Actor, company: Company, vault: Vault, now: datetime) -> list[BackupState]:
    """Ask the repository itself what it holds, and whether it can still read it."""
    need_operator(actor)
    unreadable = ""
    try:
        vault.check()
    except OutsideError as error:
        unreadable = f"{UNREADABLE}: {error}"
    states = []
    for service in company.services:
        if service.backup is None:
            continue
        states.append(_check_one(company, service, vault, unreadable, now))
    BackupState.objects.exclude(service__in=[state.service for state in states]).delete()
    return states


def _check_one(
    company: Company, service: Service, vault: Vault, unreadable: str, now: datetime
) -> BackupState:
    assert service.backup is not None  # noqa: S101 - the caller filters
    latest = None
    problem = ""
    try:
        snapshots = vault.snapshots(service.id)
    except OutsideError as error:
        problem = f"сховище не відповіло: {error}"
    else:
        judged = judge(snapshots, now, service.backup.max_age, company.policy.backup_may_shrink)
        latest = judged.latest
        if latest is None:
            problem = "жодної копії"
        elif judged.too_old:
            problem = f"остання копія старша за {service.backup.max_age_hours} год."
        elif judged.shrank:
            problem = "остання копія значно менша за попередні"
    state, _ = BackupState.objects.update_or_create(
        service=service.id,
        defaults={
            "snapshot": latest.snapshot_id if latest else "",
            "taken_at": latest.taken_at if latest else None,
            "size_bytes": latest.size_bytes if latest else 0,
            "problem": unreadable or problem,
            "checked_at": now,
        },
    )
    return state


@dataclass(frozen=True, slots=True)
class Fetched:
    snapshot: Snapshot
    folder: Path


def fetch(company: Company, service_id: str, vault: Vault, target: Path, which: str) -> Fetched:
    """Take a copy out of the repository, to bring the service back from it by hand.

    The desk itself never writes over a live database. This needs none of its own tables, because
    they may be what is lost.
    """
    service = service_of(company, service_id)
    fitting = [one for one in vault.snapshots(service.id) if one.snapshot_id.startswith(which)]
    if not fitting or (which and len(fitting) > 1):
        raise NotFound(f"{service.id}: {len(fitting)} copies fit {which or 'at all'}")
    snapshot = max(fitting, key=lambda one: one.taken_at)
    # Whatever an earlier restore has left there is somebody's data as well.
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(mode=0o700)
    folder = vault.restore(snapshot.snapshot_id, target)
    manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    broken = [f"databases/{name}.dump" for name in manifest["databases"]
              if not (folder / "databases" / f"{name}.dump").is_file()]  # fmt: skip
    for name, files in manifest["files"].items():
        found = differences(_named(name, files), _named(name, checksums(folder / "files" / name)))
        broken += [one.name for one in found]
    if broken:
        raise DeskError(f"{service.id}: not what was put into the copy: {', '.join(broken[:5])}")
    return Fetched(snapshot, folder)


def choose_drill(company: Company) -> str | None:
    """The service whose restore was proved longest ago."""
    passed = dict(
        RestoreDrill.objects.filter(outcome=RestoreDrill.Outcome.PASSED)
        .values_list("service")
        .annotate(last=Max("finished_at"))
    )
    return next_to_drill(
        {service.id: passed.get(service.id) for service in company.services if service.backup}
    )


def drill(
    actor: Actor,
    company: Company,
    service_id: str,
    outside: Outside,
    clock: Callable[[], datetime],
) -> RestoreDrill:
    """Restore the newest copy on a throwaway server and compare everything in it."""
    need_operator(actor)
    service = service_of(company, service_id)
    if service.backup is None:
        raise DeskError(f"Для «{service.name}» копії не передбачено.")
    with only_one("restore drill"):
        row = RestoreDrill.objects.create(
            service=service.id,
            started_at=clock(),
            promised_minutes=service.backup.restore_within_minutes,
            done_by=actor.login,
        )
        compared = 0
        found: tuple[Mismatch, ...] = ()
        try:
            snapshots = outside.vault.snapshots(service.id)
            if not snapshots:
                raise NotThere("жодної копії")
            newest = max(snapshots, key=lambda snapshot: snapshot.taken_at)
            row.snapshot, row.taken_at = newest.snapshot_id, newest.taken_at
            compared, found = _restore_and_compare(newest, outside)
        except OutsideError as error:
            row.detail = str(error)
        except (OSError, ValueError, KeyError) as error:
            row.detail = f"у копії не те, що туди клали: {type(error).__name__}: {error}"
        else:
            if found:
                row.detail = f"не збіглося: {len(found)}"
            elif not compared:
                row.detail = "у копії нічого не було"
        _finish(actor, service, row, compared, found, clock())
        return row


def _restore_and_compare(snapshot: Snapshot, outside: Outside) -> tuple[int, tuple[Mismatch, ...]]:
    with TemporaryDirectory(dir=outside.working_folder, prefix="drill-") as temporary:
        folder = outside.vault.restore(snapshot.snapshot_id, Path(temporary))
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        compared = 0
        found: list[Mismatch] = []
        for name, tables in manifest["databases"].items():
            restored = outside.scratch.restore(folder / "databases" / f"{name}.dump")
            compared += len(tables)
            found += differences(_named(name, tables), _named(name, restored))
        for name, files in manifest["files"].items():
            restored = checksums(folder / "files" / name)
            compared += len(files)
            found += differences(_named(name, files), _named(name, restored))
    return compared, tuple(found)


def _named(prefix: str, values: dict[str, str]) -> dict[str, str]:
    return {f"{prefix}/{name}": value for name, value in values.items()}


@transaction.atomic
def _finish(
    actor: Actor,
    service: Service,
    row: RestoreDrill,
    compared: int,
    found: tuple[Mismatch, ...],
    finished_at: datetime,
) -> None:
    row.finished_at = finished_at
    row.compared = compared
    # The first differences are enough to start looking; a broken restore can have thousands.
    row.differences = [[one.name, one.expected, one.restored] for one in found[:50]]
    row.outcome = RestoreDrill.Outcome.FAILED if row.detail else RestoreDrill.Outcome.PASSED
    row.save()
    record(
        actor, f"drill.{row.outcome}", service.id, finished_at,
        snapshot=row.snapshot, compared=compared, differences=len(found),
    )  # fmt: skip
    if row.outcome == RestoreDrill.Outcome.FAILED:
        text = f"Пробне відновлення «{service.name}» не вдалося: {row.detail}"
        tell_all({service.owner, service.deputy, DESK_CHANNEL}, text, finished_at)
