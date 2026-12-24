"""Passwords and tokens of the services: when they are due, and replacing them safely."""

import logging
import secrets
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.db.models import Exists, Max, OuterRef, Q, Subquery

from accessops.company import BY_HAND, Company, Credential
from accessops.core.access import StepKind
from accessops.core.rotation import Held, RotationDue, Why, rotation_due, who_knows
from accessops.ports import (
    Outside,
    OutsideError,
    PasswordHolder,
    Refused,
    SecretStore,
    TokenIssuer,
)
from accessops.registers.models import AccessStep, Finding, Grant, KnownAccount, Rotation
from accessops.usecases import findings
from accessops.usecases.base import (
    RUNNER,
    Actor,
    DeskError,
    NotAllowed,
    NotFound,
    need_operator,
    only_one,
    record,
    tell_all,
)
from accessops.usecases.controls import ask_to_run

log = logging.getLogger(__name__)

# What takes a role away from somebody.
CLOSING = (StepKind.DISABLE.value, StepKind.SET_ROLE.value)


@dataclass(frozen=True, slots=True)
class State:
    credential: Credential
    rotated_at: datetime | None
    due: RotationDue | None
    known_by: tuple[str, ...]  # logins of everybody who can look at it now


def states(company: Company, now: datetime) -> list[State]:
    rotated = dict(
        Rotation.objects.filter(status=Rotation.Status.DONE)
        .values_list("credential")
        .annotate(last=Max("finished_at"))
    )
    result = []
    for credential in company.credentials:
        rotated_at = rotated.get(credential.id)
        history = _who_knew(credential)
        due = rotation_due(
            rotated_at=rotated_at, max_age=credential.max_age, history=history, now=now
        )
        known_by = tuple(sorted(who_knows(history, now)))
        result.append(State(credential, rotated_at, due, known_by))
    return result


def _who_knew(credential: Credential) -> list[Held]:
    """Everyone who ever held a role that opens this credential, and until when they could look.

    The register ends an access at the agreed moment, and the door closes with the account. Where
    a person does that by hand it is later, and until then they can read a new value as well.
    """
    opens = Q(pk__in=[])
    for access in credential.known_to:
        opens |= Q(service=access.service, role=access.role)
    theirs = {"person": OuterRef("person"), "service": OuterRef("service")}
    closings = AccessStep.objects.filter(
        **theirs,
        kind__in=CLOSING,
        # Dropped: a list showed the account closed before anybody said that they had done it.
        status__in=(AccessStep.Status.DONE, AccessStep.Status.DROPPED),
    )
    grants = Grant.objects.filter(opens).select_related("person")
    history = grants.annotate(
        inside=Exists(KnownAccount.objects.filter(**theirs, role=OuterRef("role"), active=True)),
        # The last one: an earlier one may have been closed in words only.
        let_out_at=Subquery(closings.order_by("-finished_at").values("finished_at")[:1]),
    )
    return [
        Held(one.person.login, one.opened_at, _until(one, one.inside, one.let_out_at))
        for one in history
    ]


def _until(grant: Grant, inside: bool, let_out_at: datetime | None) -> datetime | None:
    agreed = grant.closed_at or grant.expires_at
    if agreed is None or inside:
        return None
    return max(agreed, let_out_at) if let_out_at else agreed


def door_closed(company: Company, service_id: str, now: datetime) -> None:
    """Somebody can no longer enter this service: see at once which passwords they knew from it."""
    if any(access.service == service_id for one in company.credentials for access in one.known_to):
        ask_to_run(RUNNER, company, "credentials", now)


def explain(due: RotationDue) -> str:
    match due.why:
        case Why.NEVER:
            return "ще ніколи не змінювали"
        case Why.AGE:
            return "минув строк"
        case Why.SOMEONE_LEFT:
            return f"більше не мають доступу, але знають: {', '.join(due.who)}"


def report_due(actor: Actor, company: Company, now: datetime) -> int:
    """Open a finding for each credential that a person has to replace."""
    need_operator(actor)
    seen = [
        findings.Seen(
            Finding.Kind.CREDENTIAL_DUE,
            state.credential.service,
            state.credential.id,
            f"{state.credential.name}: {explain(state.due)}.",
        )
        for state in states(company, now)
        if state.due and state.credential.rotates == BY_HAND
    ]
    before = set(
        Finding.objects.filter(kind=Finding.Kind.CREDENTIAL_DUE)
        .exclude(status="closed")
        .values_list("subject", flat=True)
    )
    waiting = findings.sync({Finding.Kind.CREDENTIAL_DUE}, None, seen, now)
    for one in seen:
        if one.subject not in before:
            credential = company.credential(one.subject)
            tell_all({credential.owner, credential.deputy}, f"Час змінити: {one.detail}", now)
    return waiting


@transaction.atomic
def replaced_by_hand(
    actor: Actor, company: Company, credential_id: str, note: str, now: datetime
) -> Rotation:
    """The owner says that they replaced it. The note is where the proof is, never the value."""
    credential = credential_of(company, credential_id)
    if actor.login not in {credential.owner, credential.deputy}:
        raise NotAllowed("Це підтверджує власник облікових даних або заступник.")
    if credential.rotates != BY_HAND:
        raise DeskError("Ці облікові дані служба змінює сама.")
    if not note.strip():
        raise DeskError("Напишіть, як перевірено, що старе значення вже не діє.")
    rotation = Rotation.objects.create(
        credential=credential.id,
        reason=Rotation.Reason.ASKED,
        status=Rotation.Status.DONE,
        started_at=now,
        finished_at=now,
        done_by=actor.login,
        detail=note.strip(),
    )
    record(actor, "credential.replaced", credential.id, now, by_hand=True)
    report_due(Actor(actor.login, is_operator=True), company, now)
    return rotation


def credential_of(company: Company, credential_id: str) -> Credential:
    try:
        return company.credential(credential_id)
    except StopIteration as error:
        raise NotFound("Таких облікових даних немає в реєстрі.") from error


def rotate(
    actor: Actor,
    company: Company,
    credential_id: str,
    outside: Outside,
    reason: str,
    now: datetime,
) -> Rotation:
    """Replace a credential that the desk can replace itself, and prove that the old one is dead."""
    need_operator(actor)
    credential = credential_of(company, credential_id)
    if credential.rotates == BY_HAND:
        raise DeskError("Ці облікові дані змінює людина, за інструкцією.")
    # The same lock as the account work: nobody uses the old password while it changes.
    with only_one(f"accounts {credential.service}"):
        # We hold the lock, so a rotation still marked as running belongs to a dead process.
        Rotation.objects.filter(credential=credential.id, status=Rotation.Status.RUNNING).update(
            status=Rotation.Status.FAILED, finished_at=now, detail="запуск обірвався"
        )
        rotation = Rotation.objects.create(
            credential=credential.id,
            reason=reason,
            status=Rotation.Status.RUNNING,
            started_at=now,
            done_by=actor.login,
        )
        try:
            if credential.id in outside.passwords:
                replace_password(
                    outside.secrets, credential.kept_in, outside.passwords[credential.id]
                )
            else:
                label = f"access-ops rotation {rotation.pk}"
                replace_token(
                    outside.secrets, credential.kept_in, outside.tokens[credential.id], label
                )
        except OutsideError as error:
            _finish(actor, credential, rotation, Rotation.Status.FAILED, str(error), now)
        else:
            detail = "нове значення працює, старе відхилено"
            _finish(actor, credential, rotation, Rotation.Status.DONE, detail, now)
        return rotation


@transaction.atomic
def _finish(
    actor: Actor,
    credential: Credential,
    rotation: Rotation,
    status: str,
    detail: str,
    now: datetime,
) -> None:
    rotation.status = status
    rotation.finished_at = now
    rotation.detail = detail
    rotation.save(update_fields=["status", "finished_at", "detail"])
    record(actor, f"credential.rotation_{status}", credential.id, now, reason=rotation.reason)
    if status == Rotation.Status.FAILED:
        text = f"Не вдалося змінити «{credential.name}»: {detail}"
        tell_all({credential.owner, "#it-desk"}, text, now)


def replace_password(store: SecretStore, path: str, holder: PasswordHolder) -> None:
    """Change a password whose value we choose.

    The new value is stored before the service hears of it. Whatever interrupts this, one of the
    two stored values works, and the next run finds out which.
    """
    secret = store.read(path)
    kept = {name: value for name, value in secret.values.items() if name != "pending"}
    old = kept["current"]
    version = secret.version
    pending = secret.values.get("pending")
    if pending is not None and holder.works(pending):
        # The last run changed it and died before saying so.
        log.warning("finishing an interrupted rotation", extra={"path": path})
        new = pending
    else:
        if not holder.works(old):
            raise Refused(f"{path}: the stored password is not accepted")
        new = secrets.token_urlsafe(32)
        version = store.write(path, {**kept, "pending": new}, replaces=version)
        holder.change(old, new)
        if not holder.works(new):
            raise OutsideError(f"{path}: the new password is not accepted")
    version = store.write(path, {**kept, "current": new}, replaces=version)
    if holder.works(old):
        raise OutsideError(f"{path}: the old password still works")
    store.forget_before(path, version)


def replace_token(store: SecretStore, path: str, issuer: TokenIssuer, label: str) -> None:
    """Change a token whose value the service chooses.

    If this dies after the token was issued and before it was stored, nobody knows that token.
    The next run revokes it with all the others.
    """
    secret = store.read(path)
    old = secret.values["current"]
    if not issuer.works(old):
        raise Refused(f"{path}: the stored token is not accepted")
    issued = issuer.issue(old, label)
    if not issuer.works(issued.value):
        raise OutsideError(f"{path}: the new token is not accepted")
    values = {**secret.values, "current": issued.value, "token_id": issued.token_id}
    version = store.write(path, values, replaces=secret.version)
    issuer.revoke_others(issued.value, keep=issued.token_id)
    if issuer.works(old):
        raise OutsideError(f"{path}: the old token still works")
    store.forget_before(path, version)
