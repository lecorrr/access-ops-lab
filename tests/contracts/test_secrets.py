"""Passwords of the services and envelopes with first passwords: OpenBao and its stand-in."""

import secrets
import time
from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from keepers import EMERGENCY, Door

from accessops.connectors.openbao import BaoEnvelopes, BaoSecrets, OpenBao
from accessops.fakes import FakeEnvelopes, FakeSecrets
from accessops.ports import EnvelopeStore, NotThere, OutsideError, Refused, Secret, SecretStore
from tests.contracts.conftest import lab, real

HOUR = timedelta(hours=1)


@pytest.fixture
def path() -> str:
    return f"ops/contract/{secrets.token_hex(6)}"


@pytest.fixture
def pages_bao() -> Iterator[OpenBao]:
    """OpenBao with the key of the pages."""
    opened = OpenBao(lab("DESK_OPENBAO_URL"), lab("LAB_WEB_ROLE_ID"), lab("LAB_WEB_SECRET_ID"))
    yield opened
    opened.api.close()


class TwoKeys:
    """As in life: the runner seals an envelope, the pages open it."""

    def __init__(self, runner: OpenBao, pages: OpenBao) -> None:
        self.put = BaoEnvelopes(runner).put
        self.discard = BaoEnvelopes(runner).discard
        self.take = BaoEnvelopes(pages).take


@pytest.fixture(params=["fake", pytest.param("real", marks=real)])
def envelopes(request: pytest.FixtureRequest) -> EnvelopeStore:
    if request.param == "fake":
        return FakeEnvelopes()
    return TwoKeys(request.getfixturevalue("bao"), request.getfixturevalue("pages_bao"))


@pytest.fixture
def is_kept(
    secret_store: SecretStore, request: pytest.FixtureRequest
) -> Callable[[str, int], bool]:
    """Can an old version still be read by somebody who asks for it by number?"""
    if isinstance(secret_store, FakeSecrets):
        return lambda path, version: version in secret_store.kept_versions(path)
    bao: OpenBao = request.getfixturevalue("bao")

    def asked(path: str, version: int) -> bool:
        where = path.replace("ops/", "/v1/ops/data/", 1)
        try:
            bao.call("GET", where, params={"version": version})
        except NotThere:
            return False
        return True

    return asked


def test_a_secret_has_versions_and_the_newest_is_read(secret_store: SecretStore, path: str) -> None:
    assert secret_store.write(path, {"current": "one", "login": "desk"}, replaces=0) == 1
    assert secret_store.write(path, {"current": "two", "login": "desk"}, replaces=1) == 2
    assert secret_store.read(path) == Secret({"current": "two", "login": "desk"}, 2)


@pytest.mark.parametrize("replaces", [0, 2])
def test_a_write_that_missed_a_change_is_refused(
    secret_store: SecretStore, path: str, replaces: int
) -> None:
    secret_store.write(path, {"current": "one"}, replaces=0)
    with pytest.raises(OutsideError, match="somebody else has changed it"):
        secret_store.write(path, {"current": "stale"}, replaces=replaces)
    assert secret_store.read(path) == Secret({"current": "one"}, 1)


def test_old_versions_can_be_destroyed(
    secret_store: SecretStore, path: str, is_kept: Callable[[str, int], bool]
) -> None:
    for number, value in enumerate(("one", "two", "three")):
        secret_store.write(path, {"current": value}, replaces=number)
    assert is_kept(path, 1)
    secret_store.forget_before(path, 3)
    assert [is_kept(path, version) for version in (1, 2, 3)] == [False, False, True]
    secret_store.forget_before(path, 3)  # once more changes nothing
    assert secret_store.read(path) == Secret({"current": "three"}, 3)


def test_a_missing_secret_is_said_to_be_missing(secret_store: SecretStore, path: str) -> None:
    with pytest.raises(NotThere):
        secret_store.read(path)


def test_an_envelope_opens_once(envelopes: EnvelopeStore, path: str) -> None:
    envelopes.put(path, "first password", HOUR)
    assert envelopes.take(path) == "first password"
    with pytest.raises(NotThere):
        envelopes.take(path)


def test_a_newer_envelope_replaces_the_older(envelopes: EnvelopeStore, path: str) -> None:
    envelopes.put(path, "old", HOUR)
    envelopes.put(path, "new", HOUR)
    assert envelopes.take(path) == "new"
    with pytest.raises(NotThere):
        envelopes.take(path)


def test_a_discarded_envelope_is_gone_and_discarding_nothing_is_fine(
    envelopes: EnvelopeStore, path: str
) -> None:
    envelopes.put(path, "nobody will need it", HOUR)
    envelopes.discard(path)
    envelopes.discard(path)
    with pytest.raises(NotThere):
        envelopes.take(path)


def test_an_envelope_has_to_live_for_a_while(envelopes: EnvelopeStore, path: str) -> None:
    with pytest.raises(ValueError, match="already expired"):
        envelopes.put(path, "too late", timedelta(0))


@real
def test_openbao_itself_destroys_an_envelope_in_time(
    bao: OpenBao, pages_bao: OpenBao, path: str
) -> None:
    BaoEnvelopes(bao).put(path, "short-lived", timedelta(seconds=1))
    time.sleep(1.5)  # the server's own clock is what is tested here
    with pytest.raises(NotThere):
        BaoEnvelopes(pages_bao).take(path)


@real
def test_the_key_of_the_pages_opens_envelopes_and_nothing_else(
    bao: OpenBao, pages_bao: OpenBao, path: str
) -> None:
    BaoSecrets(bao).write(path, {"current": "a password of a service"}, replaces=0)
    pages = BaoSecrets(pages_bao)
    for forbidden in (path, "ops/services/gitea", "ops/databases/backup"):
        with pytest.raises(Refused):
            pages.read(forbidden)
    with pytest.raises(Refused):
        pages.write(path, {"current": "mine now"}, replaces=1)
    with pytest.raises(Refused):
        BaoEnvelopes(pages_bao).put(path, "forged", HOUR)


@real
def test_the_key_of_the_runner_seals_envelopes_and_cannot_open_them(
    bao: OpenBao, path: str
) -> None:
    runner = BaoEnvelopes(bao)
    runner.put(path, "for its owner only", HOUR)
    with pytest.raises(Refused):
        runner.take(path)
    runner.discard(path)


# --- people: a keeper, and the emergency account that lets keepers in


@pytest.fixture
def emergency() -> Iterator[Door]:
    with Door(EMERGENCY, lab("OPENBAO_ADMIN_PASSWORD"), lab("DESK_OPENBAO_URL")) as door:
        yield door


@pytest.fixture
def keeper(emergency: Door) -> Iterator[Door]:
    password = secrets.token_urlsafe(16)
    emergency.let_in("contract.keeper", password)
    door = Door("contract.keeper", password, lab("DESK_OPENBAO_URL"))
    yield door
    emergency.show_out("contract.keeper")
    door.close()


@real
def test_a_keeper_reads_the_passwords_of_the_services_and_changes_nothing(
    bao: OpenBao, keeper: Door, path: str
) -> None:
    BaoSecrets(bao).write(path, {"current": "a password of a service"}, replaces=0)
    assert keeper.read(path.removeprefix("ops/")) == "a password of a service"
    where = path.replace("ops/", "/ops/data/")
    with pytest.raises(SystemExit, match="permission denied"):
        keeper.call("POST", where, data={"current": "mine now"})
    with pytest.raises(SystemExit, match="permission denied"):
        keeper.names()


@real
def test_a_session_ends_with_the_keeper_who_is_shown_out(
    bao: OpenBao, emergency: Door, keeper: Door, path: str
) -> None:
    BaoSecrets(bao).write(path, {"current": "a password of a service"}, replaces=0)
    assert "contract.keeper" in emergency.names()
    emergency.show_out("contract.keeper")
    assert "contract.keeper" not in emergency.names()
    with pytest.raises(SystemExit, match="permission denied"):
        keeper.read(path.removeprefix("ops/"))


@real
def test_the_emergency_account_reads_nothing_and_lets_in_nobody_with_more(emergency: Door) -> None:
    with pytest.raises(SystemExit, match="permission denied"):
        emergency.read("services/gitea")
    more: list[list[str]] = [["desk-runner"], ["keeper", "desk-runner"], ["doorkeeper"], ["root"]]
    for rights in more:
        with pytest.raises(SystemExit, match="permission denied"):
            emergency.call("POST", "/auth/userpass/users/contract.more",
                           password="long enough to be one", token_policies=rights)  # fmt: skip
    assert "contract.more" not in emergency.names()


@real
def test_nobody_gets_rid_of_the_emergency_account_with_its_own_password(emergency: Door) -> None:
    with pytest.raises(SystemExit, match="permission denied"):
        emergency.let_in(EMERGENCY, "a password that is long enough")
    with pytest.raises(SystemExit, match="permission denied"):
        emergency.show_out(EMERGENCY)
