"""What the desk relies on in every service with an API."""

import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from accessops.core.access import Account
from accessops.ports import AlreadyThere, NewAccount, NotThere
from tests.contracts.visitors import Place

Created = tuple[str, str]


def listed(place: Place, external_id: str) -> Account:
    return next(one for one in place.connector.accounts() if one.external_id == external_id)


def another_password() -> str:
    return f"{secrets.token_urlsafe(18)}-aA1"


def test_a_new_account_has_its_role_and_was_never_used(
    place: Place, newcomer: NewAccount, created: Created
) -> None:
    assert listed(place, created[0]) == Account(
        created[0], newcomer.login, newcomer.email, place.weak, active=True, last_seen=None
    )


def test_the_first_password_lets_its_owner_in_and_the_visit_is_seen(
    place: Place, newcomer: NewAccount, created: Created
) -> None:
    before = datetime.now(UTC) - timedelta(seconds=2)
    assert place.visit(newcomer.login, "not the password") is None
    visit = place.visit(newcomer.login, created[1])
    assert visit is not None
    assert visit.goes_on()
    last_seen = listed(place, created[0]).last_seen
    assert last_seen is not None
    assert before <= last_seen <= datetime.now(UTC) + timedelta(seconds=2)


def test_a_login_and_an_address_are_used_once(
    place: Place, newcomer: NewAccount, created: Created
) -> None:
    same_login = replace(newcomer, email=f"other.{newcomer.email}")
    same_address = replace(newcomer, login=f"{newcomer.login}.two")
    for who in (same_login, same_address):
        with pytest.raises(AlreadyThere, match=who.login):
            place.connector.create(who, place.weak, another_password())


def test_a_role_goes_up_and_down_and_nothing_else_changes(
    place: Place, newcomer: NewAccount, created: Created
) -> None:
    before = listed(place, created[0])
    for role in (place.strong, place.weak):
        place.connector.set_role(created[0], role)
        assert listed(place, created[0]) == replace(before, role=role)


def test_an_account_can_start_with_the_strongest_role(place: Place, newcomer: NewAccount) -> None:
    external_id = place.connector.create(newcomer, place.strong, another_password())
    try:
        assert listed(place, external_id).role == place.strong
    finally:
        place.remove(external_id)


def test_closing_ends_the_session_the_tokens_and_the_password(
    place: Place, newcomer: NewAccount, created: Created
) -> None:
    external_id, password = created
    token = place.make_token(external_id, newcomer.login, password)
    visit = place.visit(newcomer.login, password)
    assert visit is not None
    assert not token or place.token_works(token)

    place.connector.disable(external_id)

    assert not listed(place, external_id).active
    assert not visit.goes_on()
    assert not token or not place.token_works(token)
    assert place.visit(newcomer.login, password) is None


def test_what_was_closed_stays_closed_when_the_account_opens_again(
    place: Place, newcomer: NewAccount, created: Created
) -> None:
    external_id, old = created
    token = place.make_token(external_id, newcomer.login, old)
    visit = place.visit(newcomer.login, old)
    assert visit is not None
    place.connector.disable(external_id)

    fresh = another_password()
    place.connector.set_first_password(external_id, fresh)
    place.connector.enable(external_id)

    account = listed(place, external_id)
    assert (account.login, account.email, account.active) == (newcomer.login, newcomer.email, True)
    assert not token or not place.token_works(token)
    assert visit.goes_on() is place.sessions_sleep
    assert place.visit(newcomer.login, old) is None
    assert place.visit(newcomer.login, fresh) is not None


def test_a_reset_password_replaces_the_old_one(
    place: Place, newcomer: NewAccount, created: Created
) -> None:
    fresh = another_password()
    place.connector.set_first_password(created[0], fresh)
    assert place.visit(newcomer.login, created[1]) is None
    assert place.visit(newcomer.login, fresh) is not None


def test_closing_or_opening_twice_is_no_mistake(place: Place, created: Created) -> None:
    for change, active in (
        (place.connector.disable, False),
        (place.connector.enable, True),
    ):
        change(created[0])
        change(created[0])
        assert listed(place, created[0]).active is active


def test_an_account_that_does_not_exist_is_said_to_be_missing(place: Place) -> None:
    connector, nobody = place.connector, place.unknown_id
    calls: list[Callable[[], None]] = [
        lambda: connector.disable(nobody),
        lambda: connector.enable(nobody),
        lambda: connector.set_role(nobody, place.weak),
        lambda: connector.set_first_password(nobody, another_password()),
    ]
    for call in calls:
        with pytest.raises(NotThere):
            call()
