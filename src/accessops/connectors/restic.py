"""The backup repository: encrypted here, kept on a server that lets nobody delete."""

import json
import os
import subprocess
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, TypeAdapter, ValidationError

from accessops.core.backups import Snapshot
from accessops.ports import NotThere, OutsideError, Refused, Unavailable

LONGEST = 60 * 60  # seconds
# A check and a cleanup keep everybody else out of the repository for as long as they take.
PATIENTLY = ("--retry-lock", "10m")
# What restic says with its exit code, from 0.17 on.
KINDS = {10: NotThere, 11: Unavailable, 12: Refused}


class _Summary(BaseModel):
    total_bytes_processed: int


class _Snapshot(BaseModel):
    id: str
    time: datetime
    paths: list[str]
    summary: _Summary | None = None


class Restic:
    def __init__(
        self, repository: str, password: str, user: str, user_password: str, working_folder: Path
    ) -> None:
        self._environment = {
            "PATH": os.environ.get("PATH", ""),
            "RESTIC_REPOSITORY": repository,
            "RESTIC_PASSWORD": password,
            "RESTIC_REST_USERNAME": user,
            "RESTIC_REST_PASSWORD": user_password,
            "RESTIC_CACHE_DIR": str(working_folder / "restic-cache"),
            # Packs are put together here, and nothing else on our disk is writable.
            "TMPDIR": str(working_folder),
        }

    def store(self, folder: Path, service: str) -> Snapshot:
        labels = ["--host", "access-ops", "--tag", service]
        said = self._run(["backup", "--json", *labels, str(folder)])
        last = json.loads(said.splitlines()[-1])
        if last.get("message_type") != "summary" or not last.get("snapshot_id"):
            raise OutsideError("restic: the backup ended without a snapshot")
        return self._facts(self._listed([last["snapshot_id"]])[0])

    def snapshots(self, service: str) -> list[Snapshot]:
        return [self._facts(one) for one in self._listed(["--tag", service])]

    def restore(self, snapshot_id: str, target: Path) -> Path:
        found = self._listed([snapshot_id])
        if not found:
            raise NotThere(f"no snapshot {snapshot_id}")
        folder = target / Path(found[0].paths[0]).name
        self._run(["restore", f"{found[0].id}:{found[0].paths[0]}", "--target", str(folder)])
        return folder

    def check(self) -> None:
        # A seventh of the stored data each day, so that every byte is read once a week.
        part = datetime.now(UTC).weekday() + 1
        self._run(["check", f"--read-data-subset={part}/7"])

    def prepare(self) -> None:
        """Create the repository unless it is already there."""
        try:
            self._run(["cat", "config"])
        except NotThere:
            self._run(["init"])

    def by_hand(self, arguments: Sequence[str]) -> int:
        """For a person at the console: restic asks, answers and chooses the exit code itself."""
        command = ["restic", *arguments]
        return subprocess.run(command, env=self._environment, check=False).returncode  # noqa: S603

    def _listed(self, which: Sequence[str]) -> list[_Snapshot]:
        said = self._run(["snapshots", "--json", *which])
        try:
            return TypeAdapter(list[_Snapshot]).validate_json(said)
        except ValidationError as error:
            raise OutsideError("restic: the list of snapshots has another shape") from error

    @staticmethod
    def _facts(one: _Snapshot) -> Snapshot:
        size = one.summary.total_bytes_processed if one.summary else 0
        return Snapshot(one.id, one.time.astimezone(UTC), size)

    def _run(self, arguments: Sequence[str]) -> str:
        what = f"restic {arguments[0]}"
        try:
            done = subprocess.run(  # noqa: S603 - a fixed program, no shell
                ["restic", *PATIENTLY, *arguments],  # noqa: S607 - on the PATH of our own image
                env=self._environment, capture_output=True, text=True, timeout=LONGEST, check=False,
            )  # fmt: skip
        except subprocess.TimeoutExpired as error:
            raise Unavailable(f"{what}: no end after {LONGEST} s") from error
        if done.returncode:
            said = _last_words(done.stderr)
            # An unknown snapshot has no exit code of its own.
            kind = NotThere if "no matching ID" in said else KINDS.get(done.returncode)
            raise (kind or OutsideError)(f"{what} failed: {said}")
        return done.stdout


def _last_words(errors: str) -> str:
    """With --json restic wraps its last error into an object."""
    last = (errors.strip().splitlines() or [""])[-1]
    with suppress(ValueError, KeyError, TypeError):  # plain text, as it is without --json
        last = str(json.loads(last)["message"])
    return " ".join(last.split())[:300]
