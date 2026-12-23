"""Rights need both the group from the sign-in service and an open grant."""

from datetime import date

import pytest

from accessops.registers.models import Grant
from accessops.usecases.base import NotAllowed
from accessops.usecases.who import actor_for
from tests.world import DEVELOPER, OPERATOR, SECURITY, World


def test_a_group_added_past_the_desk_gives_nothing(settled: World) -> None:
    actor = actor_for(settled.company, DEVELOPER, {"operator", "auditor"}, settled.now)
    assert not actor.is_operator
    assert not actor.may_read_registers


def test_a_grant_without_the_group_gives_nothing_yet(settled: World) -> None:
    assert not actor_for(settled.company, OPERATOR, {"employee"}, settled.now).is_operator


def test_both_together_do(settled: World) -> None:
    assert settled.actor(OPERATOR).is_operator
    assert settled.actor(SECURITY).is_auditor
    assert not settled.actor(SECURITY).is_operator


def test_a_right_ends_with_its_grant_and_not_with_the_session(settled: World) -> None:
    Grant.objects.filter(person__login=OPERATOR, role="operator").update(
        expires_at=settled.later(hours=1)
    )
    assert not settled.actor(OPERATOR).is_operator


def test_a_leaver_and_a_stranger_are_turned_away(settled: World) -> None:
    settled.change_hr("E5", last_day=date(2026, 12, 22))
    settled.sync()
    for login in (DEVELOPER, "nobody.here"):
        with pytest.raises(NotAllowed, match="не має доступу"):
            settled.actor(login)
