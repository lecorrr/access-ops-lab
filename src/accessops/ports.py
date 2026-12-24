"""What the use cases need from the outside, and how it may fail.

Every error message is safe to log and to show to an operator: it names the service and the
call, never a password, a token or an answer's body.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from accessops.core.access import Account
from accessops.core.backups import Snapshot


class OutsideError(Exception):
    """Something outside did not do what was asked."""


class Unavailable(OutsideError):
    """No answer, or an answer that says "later". Worth trying again."""


class Refused(OutsideError):
    """The service does not accept the desk's credential, or not for this."""


class AlreadyThere(OutsideError):
    """An account with this login or email exists."""


class NotThere(OutsideError):
    """The account, secret or snapshot does not exist."""


class Full(OutsideError):
    """The service takes nobody else, whoever it is, until somebody makes room."""


# --- people and accounts


@dataclass(frozen=True, slots=True)
class HrRow:
    employee_id: str
    full_name: str
    email: str  # empty: the desk makes one from the login
    department: str
    position: str
    manager_id: str
    start_date: date
    last_day: date | None


class HrTable(Protocol):
    def rows(self) -> list[HrRow]: ...


@dataclass(frozen=True, slots=True)
class NewAccount:
    login: str
    email: str
    first_name: str
    last_name: str


class ServiceConnector(Protocol):
    """Accounts of one service, with roles named as in the register."""

    def accounts(self) -> list[Account]: ...

    def create(self, who: NewAccount, role: str, first_password: str) -> str:
        """Create an active account and return its id in the service."""

    def enable(self, external_id: str) -> None: ...

    def set_role(self, external_id: str, role: str) -> None: ...

    def set_first_password(self, external_id: str, password: str) -> None: ...

    def disable(self, external_id: str) -> None:
        """Close the account, end its sessions and revoke its personal tokens."""


# --- secrets


@dataclass(frozen=True, slots=True)
class Secret:
    values: Mapping[str, str]
    version: int


class SecretStore(Protocol):
    def read(self, path: str) -> Secret: ...

    def write(self, path: str, values: Mapping[str, str], replaces: int) -> int:
        """Store a new version if `replaces` is still the current one; 0 means "is not there"."""

    def forget_before(self, path: str, version: int) -> None:
        """Destroy every version older than `version`."""


class EnvelopeStore(Protocol):
    """Values that are read once and expire by themselves."""

    def put(self, path: str, value: str, lives: timedelta) -> None: ...

    def take(self, path: str) -> str:
        """Return the value and destroy it."""

    def discard(self, path: str) -> None: ...


class PasswordHolder(Protocol):
    """A credential whose value we choose: a password of the desk's own account."""

    def change(self, current: str, new: str) -> None: ...

    def works(self, value: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class IssuedToken:
    token_id: str
    value: str


class TokenIssuer(Protocol):
    """A credential whose value the service chooses."""

    def issue(self, current: str, label: str) -> IssuedToken: ...

    def works(self, value: str) -> bool: ...

    def revoke_others(self, current: str, keep: str) -> int:
        """Revoke every token of the account but `keep`; return how many there were."""


# --- upkeep


@dataclass(frozen=True, slots=True)
class CertificateFacts:
    ends_at: datetime
    issuer: str
    problem: str  # empty when a browser that trusts our authority would accept it


class CertificateProbe(Protocol):
    def read(self, host: str, port: int) -> CertificateFacts: ...


class DomainLookup(Protocol):
    def ends_at(self, domain: str) -> datetime: ...


class Vault(Protocol):
    """The backup repository: it accepts additions and gives them back."""

    def store(self, folder: Path, service: str) -> Snapshot: ...

    def snapshots(self, service: str) -> list[Snapshot]: ...

    def restore(self, snapshot_id: str, target: Path) -> Path:
        """Write the snapshot under `target` and return the folder that was stored."""

    def check(self) -> None:
        """Read a part of the repository and verify it; raise when something is wrong."""


class Dumper(Protocol):
    """Copies of live data, each with a manifest of what is inside."""

    def dump_database(self, name: str, folder: Path) -> dict[str, str]:
        """Write the dump into `folder`; return table -> rows at the very moment of the dump."""

    def copy_files(self, name: str, folder: Path) -> dict[str, str]:
        """Copy a service's files into `folder`; return path -> checksum."""


class ScratchDatabase(Protocol):
    """A separate, throwaway server where restores are tried."""

    def restore(self, dump: Path) -> dict[str, str]:
        """Restore into an empty database and return table -> rows."""


class Chat(Protocol):
    def send(self, to: str, text: str) -> None:
        """Send to a login, or to a channel when `to` starts with #."""


@dataclass(frozen=True, slots=True)
class Outside:
    """Everything outside, built once per process by `wiring`."""

    hr: HrTable
    services: Mapping[str, ServiceConnector]
    envelopes: EnvelopeStore
    secrets: SecretStore
    passwords: Mapping[str, PasswordHolder]  # by credential id
    tokens: Mapping[str, TokenIssuer]  # by credential id
    certificates: CertificateProbe
    domains: DomainLookup
    vault: Vault
    dumper: Dumper
    scratch: ScratchDatabase
    chat: Chat
    working_folder: Path
