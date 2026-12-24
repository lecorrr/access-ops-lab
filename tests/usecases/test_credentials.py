"""Which passwords are due, and a replacement that survives being killed half-way."""

from collections.abc import Mapping
from datetime import date, timedelta

import pytest

from accessops.core.access import Account
from accessops.fakes import FakePassword, FakeSecrets, FakeTokens
from accessops.ports import IssuedToken, OutsideError, Refused
from accessops.registers.models import AccessStep, ControlRun, Finding, Rotation
from accessops.usecases import by_hand, credentials, requests
from accessops.usecases.base import DeskError, NotAllowed, NotFound
from accessops.usecases.requests import Ask
from tests.world import DEVELOPER, OPERATOR, OWNER, SECURITY, SELLER, World

PATH = "ops/services/code"


class Killed(BaseException):
    """The process died. Not an Exception, so that no handler takes it for a failed call."""


class Dying(FakeSecrets):
    """Dies right before its n-th write."""

    def __init__(self) -> None:
        super().__init__()
        self.writes_left = 1000

    def write(self, path: str, values: Mapping[str, str], replaces: int) -> int:
        if self.writes_left == 0:
            raise Killed
        self.writes_left -= 1
        return super().write(path, values, replaces)


@pytest.fixture
def store() -> Dying:
    store = Dying()
    store.write(PATH, {"current": "old", "login": "desk"}, replaces=0)
    return store


# --- a password that we choose


def test_a_replaced_password_works_and_the_old_one_does_not(store: Dying) -> None:
    holder = FakePassword("old")
    credentials.replace_password(store, PATH, holder)
    secret = store.read(PATH)
    assert holder.works(secret.values["current"])
    assert not holder.works("old")
    assert secret.values["login"] == "desk"
    assert "pending" not in secret.values
    assert store.kept_versions(PATH) == [secret.version]


@pytest.mark.parametrize("writes", [0, 1])
def test_a_replacement_killed_at_any_write_is_finished_by_the_next(
    store: Dying, writes: int
) -> None:
    holder = FakePassword("old")
    store.writes_left = writes
    with pytest.raises(Killed):
        credentials.replace_password(store, PATH, holder)
    values = store.read(PATH).values
    # Whatever happened, a stored value opens the door.
    assert any(holder.works(values[name]) for name in ("current", "pending") if name in values)

    store.writes_left = 1000
    credentials.replace_password(store, PATH, holder)
    assert holder.works(store.read(PATH).values["current"])
    assert not holder.works("old")


def test_a_pending_value_that_never_reached_the_service_is_forgotten(store: Dying) -> None:
    holder = FakePassword("old")
    store.write(PATH, {"current": "old", "pending": "never-sent"}, replaces=1)
    credentials.replace_password(store, PATH, holder)
    assert not holder.works("never-sent")
    assert holder.works(store.read(PATH).values["current"])


def test_a_stored_password_that_is_not_accepted_is_not_a_reason_to_guess(store: Dying) -> None:
    holder = FakePassword("changed by hand")
    with pytest.raises(Refused, match="is not accepted"):
        credentials.replace_password(store, PATH, holder)
    assert store.read(PATH).values["current"] == "old"


def test_an_old_password_that_still_works_is_a_failure(store: Dying) -> None:
    class Forgiving(FakePassword):
        def works(self, value: str) -> bool:
            return value == "old" or super().works(value)

    with pytest.raises(OutsideError, match="the old password still works"):
        credentials.replace_password(store, PATH, Forgiving("old"))


def test_a_new_password_that_does_not_work_is_a_failure_and_the_old_one_stays(
    store: Dying,
) -> None:
    class Deaf(FakePassword):
        def change(self, current: str, new: str) -> None:
            """Says yes and does nothing."""

    with pytest.raises(OutsideError, match="the new password is not accepted"):
        credentials.replace_password(store, PATH, Deaf("old"))
    assert store.read(PATH).values["current"] == "old"


# --- a token that the service makes up


def test_a_stored_token_that_is_not_accepted_is_not_a_reason_to_guess(store: Dying) -> None:
    with pytest.raises(Refused, match="the stored token is not accepted"):
        credentials.replace_token(store, PATH, FakeTokens("another"), "rotation 1")


def test_a_new_token_that_does_not_work_does_not_replace_the_old_one(store: Dying) -> None:
    class Broken(FakeTokens):
        def issue(self, current: str, label: str) -> IssuedToken:
            return IssuedToken("token-2", "never valid")

    issuer = Broken("old")
    with pytest.raises(OutsideError, match="the new token is not accepted"):
        credentials.replace_token(store, PATH, issuer, "rotation 1")
    assert store.read(PATH).values["current"] == "old"
    assert issuer.works("old")


def test_an_old_token_that_still_works_is_a_failure(store: Dying) -> None:
    class Forgetful(FakeTokens):
        def revoke_others(self, current: str, keep: str) -> int:
            return 0

    with pytest.raises(OutsideError, match="the old token still works"):
        credentials.replace_token(store, PATH, Forgetful("old"), "rotation 1")


def test_a_replaced_token_is_the_only_one_left(store: Dying) -> None:
    issuer = FakeTokens("old", "forgotten by someone")
    credentials.replace_token(store, PATH, issuer, "rotation 1")
    assert list(issuer.live.values()) == [store.read(PATH).values["current"]]


def test_a_token_that_was_issued_and_lost_is_revoked_by_the_next_run(store: Dying) -> None:
    issuer = FakeTokens("old")
    store.writes_left = 0
    with pytest.raises(Killed):
        credentials.replace_token(store, PATH, issuer, "rotation 1")
    assert len(issuer.live) == 2  # the old one, and one that nobody knows
    store.writes_left = 1000
    credentials.replace_token(store, PATH, issuer, "rotation 2")
    assert list(issuer.live.values()) == [store.read(PATH).values["current"]]


# --- the register


def test_a_credential_nobody_ever_replaced_is_due(settled: World) -> None:
    due = {one.credential.id: one.due for one in credentials.states(settled.company, settled.now)}
    assert {name for name, reason in due.items() if reason} == {
        "code-desk", "chat-desk", "crm-shared",
    }  # fmt: skip
    assert credentials.report_due(settled.actor(OPERATOR), settled.company, settled.now) == 1
    assert Finding.objects.get().subject == "crm-shared"
    assert "ще ніколи не змінювали" in settled.told(OWNER)[0]


def test_a_rotation_leaves_a_trace_without_the_value(settled: World) -> None:
    rotation = credentials.rotate(
        settled.actor(OPERATOR), settled.company, "code-desk", settled.outside,
        "never_rotated", settled.now,
    )  # fmt: skip
    assert rotation.status == "done"
    current = settled.secrets.read(PATH).values["current"]
    assert current != "code-0"
    assert current not in rotation.detail
    assert settled.journal("credential.rotation_done") == ["code-desk"]


def test_a_failed_rotation_says_why_and_whom_it_concerns(settled: World) -> None:
    settled.code_password.password = "changed by hand"
    rotation = credentials.rotate(
        settled.actor(OPERATOR), settled.company, "code-desk", settled.outside, "asked",
        settled.now,
    )  # fmt: skip
    assert rotation.status == "failed"
    assert "is not accepted" in rotation.detail
    assert any("Не вдалося змінити «Пароль desk у коді»" in text for text in settled.told(OWNER))


def test_a_rotation_that_failed_shows_in_the_weekly_run(world: World) -> None:
    world.code_password.password = "changed by hand"
    world.run_due()
    run = world.last_run("rotation")
    assert (run.outcome, run.summary) == ("failed", "змінено: 1, не вдалося: 1")
    assert run.evidence["rotated"] == ["chat-desk"]
    assert "is not accepted" in run.evidence["failed"][0]


def test_a_rotation_that_died_does_not_block_the_next(settled: World) -> None:
    Rotation.objects.create(
        credential="code-desk", reason="too_old", status="running",
        started_at=settled.now - timedelta(hours=1), done_by="runner",
    )  # fmt: skip
    rotation = credentials.rotate(
        settled.actor(OPERATOR), settled.company, "code-desk", settled.outside, "asked",
        settled.now,
    )  # fmt: skip
    assert rotation.status == "done"
    assert Rotation.objects.filter(status="failed", detail="запуск обірвався").count() == 1


def test_a_credential_is_due_the_day_somebody_who_knew_it_leaves(settled: World) -> None:
    replace_crm(settled)
    settled.later(days=1)
    settled.change_hr("E7", last_day=date(2026, 12, 24))
    settled.sync()
    settled.later(hours=9)
    settled.bring_up_to_date()
    state = next(
        one for one in credentials.states(settled.company, settled.now)
        if one.credential.id == "crm-shared"
    )  # fmt: skip
    assert state.due
    assert credentials.explain(state.due) == f"більше не мають доступу, але знають: {SELLER}"


def due_in_crm(world: World) -> str:
    """Why the shared password of the CRM has to change, in words, or nothing."""
    states = credentials.states(world.company, world.now)
    due = next(one.due for one in states if one.credential.id == "crm-shared")
    return credentials.explain(due) if due else ""


@pytest.fixture
def leaver(settled: World) -> World:
    """The seller has left. Their account in the CRM can only be closed by hand, and is not yet."""
    list_crm(settled, active=True)
    replace_crm(settled)
    settled.change_hr("E7", last_day=date(2026, 12, 23))
    settled.sync()
    settled.later(hours=12)
    settled.bring_up_to_date()
    by_hand.plan(settled.actor(OPERATOR), settled.company, "crm", settled.now)
    assert "crm:manager" not in settled.roles(SELLER)
    return settled


def list_crm(world: World, active: bool) -> None:
    account = Account("m", SELLER, "mariia.prodazh@test.example", "manager", active=active)
    by_hand.import_list(world.actor(OPERATOR), world.company, "crm", [account], world.now)


def close_the_door(world: World) -> None:
    task = AccessStep.objects.get(service="crm", kind="disable", status="open")
    by_hand.finish_task(world.actor(OPERATOR), world.company, task.pk, "", world.now)


def test_the_locks_change_after_the_door_is_closed_and_not_before(leaver: World) -> None:
    assert due_in_crm(leaver) == ""
    ControlRun.objects.filter(control="credentials").delete()
    leaver.later(hours=1)
    close_the_door(leaver)
    assert due_in_crm(leaver) == f"більше не мають доступу, але знають: {SELLER}"
    assert ControlRun.objects.get(control="credentials").outcome == "asked", "at once"


def test_a_password_changed_while_the_door_was_open_changes_again(leaver: World) -> None:
    replace_crm(leaver)
    leaver.later(hours=1)
    close_the_door(leaver)
    assert SELLER in due_in_crm(leaver)


def test_a_door_that_was_closed_only_in_words_does_not_count(leaver: World) -> None:
    close_the_door(leaver)
    leaver.later(minutes=5)
    replace_crm(leaver)
    leaver.later(days=1)
    list_crm(leaver, active=True)  # and there they are
    leaver.later(hours=1)
    close_the_door(leaver)
    assert SELLER in due_in_crm(leaver), "they could read what was new yesterday"


def test_a_door_that_a_list_shows_closed_counts_as_well(leaver: World) -> None:
    replace_crm(leaver)
    ControlRun.objects.filter(control="credentials").delete()
    leaver.later(hours=1)
    list_crm(leaver, active=False)
    assert SELLER in due_in_crm(leaver)
    assert ControlRun.objects.filter(control="credentials", outcome="asked").exists()


def test_the_desk_looks_at_the_passwords_after_it_closed_a_door_itself(settled: World) -> None:
    ControlRun.objects.filter(control="credentials").delete()
    settled.change_hr("E5", last_day=date(2026, 12, 23))
    settled.sync()
    settled.later(hours=12)
    settled.bring_up_to_date()
    assert settled.reconcile("code").done
    assert ControlRun.objects.filter(control="credentials", outcome="asked").exists()


def test_temporary_admin_rights_that_ran_out_make_the_password_due(settled: World) -> None:
    credentials.rotate(
        settled.actor(OPERATOR), settled.company, "code-desk", settled.outside, "asked",
        settled.now,
    )  # fmt: skip
    request = requests.ask_for_access(
        settled.actor(DEVELOPER), settled.company, DEVELOPER, Ask("code", "admin", 1, "х"),
        settled.now,
    )  # fmt: skip
    for login in (OWNER, SECURITY):
        requests.decide(settled.actor(login), settled.company, request.pk, True, "", settled.now)
    settled.later(days=2)
    due = {one.credential.id: one.due for one in credentials.states(settled.company, settled.now)}
    assert due["code-desk"]
    assert due["code-desk"].who == (DEVELOPER,)


def replace_crm(world: World) -> Rotation:
    return credentials.replaced_by_hand(
        world.actor(OWNER), world.company, "crm-shared", "старим не входить", world.now
    )


def test_the_owner_confirms_what_was_replaced_by_hand(settled: World) -> None:
    credentials.report_due(settled.actor(OPERATOR), settled.company, settled.now)
    replace_crm(settled)
    assert Finding.objects.get().status == "closed"


@pytest.mark.parametrize(
    ("who", "credential", "note", "error", "message"),
    [
        (SECURITY, "crm-shared", "так", NotAllowed, "власник облікових даних"),
        (OWNER, "code-desk", "так", DeskError, "змінює сама"),
        (OWNER, "crm-shared", " ", DeskError, "старе значення вже не діє"),
        (OWNER, "nope", "так", NotFound, "немає в реєстрі"),
    ],
)
def test_a_replacement_by_hand_is_not_taken_on_trust(
    settled: World, who: str, credential: str, note: str, error: type[DeskError], message: str
) -> None:
    with pytest.raises(error, match=message):
        credentials.replaced_by_hand(
            settled.actor(who), settled.company, credential, note, settled.now
        )


def test_the_desk_does_not_rotate_what_a_person_has_to(settled: World) -> None:
    with pytest.raises(DeskError, match="змінює людина"):
        credentials.rotate(
            settled.actor(OPERATOR), settled.company, "crm-shared", settled.outside, "asked",
            settled.now,
        )  # fmt: skip
