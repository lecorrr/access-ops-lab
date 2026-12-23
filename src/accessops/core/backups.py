"""What counts as a good backup, and what a restore drill has to prove."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True, slots=True)
class Snapshot:
    snapshot_id: str
    taken_at: datetime
    size_bytes: int


@dataclass(frozen=True, slots=True)
class BackupState:
    latest: Snapshot | None
    too_old: bool
    shrank: bool  # much smaller than the ones before it: often an empty or cut-off dump

    @property
    def good(self) -> bool:
        return self.latest is not None and not self.too_old and not self.shrank


def judge(
    snapshots: Sequence[Snapshot], now: datetime, max_age: timedelta, may_shrink: float
) -> BackupState:
    """Judge the newest snapshot by its age and by the typical size of the ones before it."""
    if not snapshots:
        return BackupState(None, too_old=True, shrank=False)
    *earlier, latest = sorted(snapshots, key=lambda snapshot: snapshot.taken_at)
    shrank = False
    if earlier:
        # The median, so that one odd night does not move what is normal.
        sizes = sorted(snapshot.size_bytes for snapshot in earlier[-7:])
        shrank = latest.size_bytes < sizes[len(sizes) // 2] * (1 - may_shrink)
    return BackupState(latest, too_old=now - latest.taken_at > max_age, shrank=shrank)


@dataclass(frozen=True, slots=True, order=True)
class Mismatch:
    name: str
    expected: str | None
    restored: str | None


def differences(expected: Mapping[str, str], restored: Mapping[str, str]) -> tuple[Mismatch, ...]:
    """Everything that is missing, extra or different after a restore."""
    return tuple(
        Mismatch(name, expected.get(name), restored.get(name))
        for name in sorted(expected.keys() | restored.keys())
        if expected.get(name) != restored.get(name)
    )


def next_to_drill(last_drilled: Mapping[str, datetime | None]) -> str | None:
    """The target whose restore was proved longest ago; one that never was goes first."""
    if not last_drilled:
        return None

    def order(name: str) -> tuple[bool, float, str]:
        drilled_at = last_drilled[name]
        return (drilled_at is not None, drilled_at.timestamp() if drilled_at else 0.0, name)

    return min(last_drilled, key=order)
