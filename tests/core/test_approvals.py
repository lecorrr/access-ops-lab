from itertools import product

import pytest

from accessops.core.approvals import (
    Deciders,
    RequestRefused,
    RoleTerms,
    Voice,
    can_be_approved,
    check_days,
    may_decide,
    voice_of,
)

DECIDERS = Deciders(owner="oksana", deputy="taras", security="roman", security_deputy="lesia")


def test_the_owner_and_the_deputy_speak_for_the_service() -> None:
    assert may_decide(Voice.OWNER, DECIDERS, {"ivan"}, ()) == {"oksana", "taras"}
    assert may_decide(Voice.SECURITY, DECIDERS, {"ivan"}, ()) == {"roman", "lesia"}


def test_nobody_decides_on_a_request_they_are_part_of() -> None:
    assert may_decide(Voice.OWNER, DECIDERS, {"oksana"}, ()) == {"taras"}
    assert may_decide(Voice.OWNER, DECIDERS, {"oksana", "taras"}, ()) == set()


def test_two_approvals_are_two_people() -> None:
    both = Deciders(owner="roman", deputy="taras", security="roman", security_deputy="lesia")
    assert may_decide(Voice.SECURITY, both, {"ivan"}, {"roman"}) == {"lesia"}


@pytest.mark.parametrize(
    ("deciders", "involved", "possible"),
    [
        (DECIDERS, {"ivan"}, True),
        (DECIDERS, {"oksana"}, True),
        (DECIDERS, {"oksana", "taras"}, False),
        (Deciders("roman", "taras", "roman", "taras"), {"ivan"}, True),
        # Only one person is left who could speak for both.
        (Deciders("roman", "taras", "roman", "taras"), {"taras"}, False),
    ],
)
def test_a_request_can_be_approved_while_enough_people_remain(
    deciders: Deciders, involved: set[str], possible: bool
) -> None:
    assert can_be_approved((Voice.OWNER, Voice.SECURITY), deciders, involved) is possible


def test_one_voice_or_none_is_simpler() -> None:
    assert can_be_approved((), DECIDERS, {"oksana"})
    assert can_be_approved((Voice.OWNER,), DECIDERS, {"oksana"})
    assert not can_be_approved((Voice.OWNER,), DECIDERS, {"oksana", "taras"})


def test_can_be_approved_agrees_with_trying_every_pair() -> None:
    names = ["a", "b", "c"]
    for owner, deputy, security, second, asker in product(names, repeat=5):
        deciders = Deciders(owner, deputy, security, second)
        pairs = [
            (one, two)
            for one in may_decide(Voice.OWNER, deciders, {asker}, ())
            for two in may_decide(Voice.SECURITY, deciders, {asker}, {one})
        ]
        assert can_be_approved((Voice.OWNER, Voice.SECURITY), deciders, {asker}) is bool(pairs)


BOTH = (Voice.OWNER, Voice.SECURITY)
# Roman speaks for either: owns the service and is responsible for security.
ROMAN_TWICE = Deciders(owner="roman", deputy="taras", security="roman", security_deputy="lesia")


@pytest.mark.parametrize(
    ("login", "outstanding", "deciders", "involved", "decided", "voice"),
    [
        ("oksana", BOTH, DECIDERS, {"ivan"}, (), Voice.OWNER),
        ("lesia", BOTH, DECIDERS, {"ivan"}, (), Voice.SECURITY),
        ("ivan", BOTH, DECIDERS, {"ivan"}, (), None),
        ("oksana", BOTH, DECIDERS, {"oksana"}, (), None),
        ("oksana", (Voice.SECURITY,), DECIDERS, {"ivan"}, {"oksana"}, None),
        ("roman", BOTH, ROMAN_TWICE, {"ivan"}, (), Voice.OWNER),
        # Lesia asks, so only Roman is left for security, and Taras has to speak as the owner.
        ("roman", BOTH, ROMAN_TWICE, {"lesia"}, (), Voice.SECURITY),
        # Nobody else is left for either. The first voice counts, and the request waits.
        ("roman", BOTH, ROMAN_TWICE, {"lesia", "taras"}, (), Voice.OWNER),
        ("roman", (Voice.SECURITY,), ROMAN_TWICE, {"ivan"}, {"roman"}, None),
    ],
)
def test_who_could_speak_for_either_leaves_the_other_voice_to_somebody_else(
    login: str,
    outstanding: tuple[Voice, ...],
    deciders: Deciders,
    involved: set[str],
    decided: set[str],
    voice: Voice | None,
) -> None:
    assert voice_of(login, outstanding, deciders, involved, decided) is voice


@pytest.mark.parametrize(
    ("max_days", "days", "message"),
    [
        (14, None, "не довше ніж на 14"),
        (14, 15, "не довше ніж на 14"),
        (14, 0, "щонайменше на один день"),
        (None, -1, "щонайменше на один день"),
    ],
)
def test_the_time_limit_of_a_role_is_kept(
    max_days: int | None, days: int | None, message: str
) -> None:
    with pytest.raises(RequestRefused, match=message):
        check_days(RoleTerms((Voice.OWNER,), max_days), days)


@pytest.mark.parametrize(("max_days", "days"), [(14, 14), (14, 1), (None, None), (None, 400)])
def test_days_within_the_limit_are_fine(max_days: int | None, days: int | None) -> None:
    check_days(RoleTerms((Voice.OWNER,), max_days), days)
