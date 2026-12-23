import json
import shutil
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from accessops.core.backups import Snapshot
from accessops.files import checksums
from accessops.ports import CertificateFacts, HrRow, NotThere, OutsideError, Unavailable


class FakeHrTable:
    def __init__(self, *rows: HrRow) -> None:
        self.people = {row.employee_id: row for row in rows}

    def rows(self) -> list[HrRow]:
        return list(self.people.values())


class FakeCertificates:
    def __init__(self, **facts: CertificateFacts) -> None:
        self.facts = {host.replace("_", "."): one for host, one in facts.items()}

    def read(self, host: str, port: int) -> CertificateFacts:
        if host not in self.facts:
            raise Unavailable(f"{host}:{port} does not answer")
        return self.facts[host]


class FakeDomains:
    def __init__(self) -> None:
        self.ends: dict[str, datetime] = {}

    def ends_at(self, domain: str) -> datetime:
        if domain not in self.ends:
            raise NotThere(f"the registry does not know {domain}")
        return self.ends[domain]


class FakeDumper:
    """Databases as JSON: table -> number of rows. Files as text."""

    def __init__(self) -> None:
        self.databases: dict[str, dict[str, str]] = {}
        self.files: dict[str, dict[str, str]] = {}

    def dump_database(self, name: str, folder: Path) -> dict[str, str]:
        if name not in self.databases:
            raise Unavailable(f"no connection to {name}")
        tables = self.databases[name]
        (folder / f"{name}.dump").write_text(json.dumps(tables), encoding="utf-8")
        return dict(tables)

    def copy_files(self, name: str, folder: Path) -> dict[str, str]:
        if name not in self.files:
            raise NotThere(f"no folder {name}")
        for path, text in self.files[name].items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return checksums(folder)


class FakeScratch:
    def __init__(self) -> None:
        self.loses: set[str] = set()  # tables that do not survive the restore

    def restore(self, dump: Path) -> dict[str, str]:
        if not dump.is_file():
            raise OutsideError(f"{dump.name} is not in the copy")
        try:
            tables: dict[str, str] = json.loads(dump.read_text(encoding="utf-8"))
        except ValueError as error:
            raise OutsideError(f"{dump.name} is damaged") from error
        return {name: rows for name, rows in tables.items() if name not in self.loses}


class FakeVault:
    def __init__(self, folder: Path, clock: Callable[[], datetime]) -> None:
        self.folder = folder
        self._clock = clock
        self._snapshots: dict[str, list[Snapshot]] = {}
        self.is_damaged = False

    def store(self, folder: Path, service: str) -> Snapshot:
        snapshot_id = f"{service}-{sum(map(len, self._snapshots.values())) + 1}"
        shutil.copytree(folder, self.folder / snapshot_id)
        size = sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
        snapshot = Snapshot(snapshot_id, self._clock(), size)
        self._snapshots.setdefault(service, []).append(snapshot)
        return snapshot

    def snapshots(self, service: str) -> list[Snapshot]:
        return list(self._snapshots.get(service, []))

    def restore(self, snapshot_id: str, target: Path) -> Path:
        source = self.folder / snapshot_id
        if not source.is_dir():
            raise NotThere(f"no snapshot {snapshot_id}")
        shutil.copytree(source, target / "restored")
        return target / "restored"

    def check(self) -> None:
        if self.is_damaged:
            raise OutsideError("pack 1a2b does not match its checksum")


class FakeChat:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.unknown: set[str] = set()
        self.is_down = False

    def send(self, to: str, text: str) -> None:
        if self.is_down:
            raise Unavailable("the chat does not answer")
        if to in self.unknown:
            raise NotThere(f"no {to} in the chat")
        self.sent.append((to, text))
