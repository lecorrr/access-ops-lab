"""The list of people follows the HR table, and a broken table cannot send everybody home."""

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from accessops.registers.models import Person
from accessops.usecases import people
from accessops.usecases.base import DeskError, NotAllowed, NotFound
from accessops.usecases.people import SyncRefused
from tests.world import DEVELOPER, OPERATOR, OWNER, SELLER, World, hr_row


def test_a_newcomer_gets_a_login_and_an_address_made_from_the_name(world: World) -> None:
    person = world.person(DEVELOPER)
    assert person.email == "petro.rozrobnyk@test.example"
    assert person.manager == world.person(OWNER)
    assert world.journal("person.joined")[4] == DEVELOPER


def test_a_second_sync_of_the_same_table_changes_nothing(world: World) -> None:
    before = Person.objects.count()
    result = world.sync()
    assert (result.joined, result.changed, result.leaving) == ([], [], [])
    assert Person.objects.count() == before == 7


def test_a_namesake_gets_the_next_login_even_after_the_first_one_left(world: World) -> None:
    world.change_hr("E5", last_day=date(2026, 12, 1))
    world.sync()
    world.hr.people["E8"] = hr_row(8, "Петро Розробник", "Розробка", "Розробник")
    assert world.sync().joined == ["petro.rozrobnyk2"]


def test_a_move_to_another_team_is_recorded_with_both_values(world: World) -> None:
    world.change_hr("E5", department="Продажі", position="Менеджер")
    assert world.sync().changed == [DEVELOPER]
    entry = Person.objects.get(login=DEVELOPER)
    assert (entry.department, entry.position) == ("Продажі", "Менеджер")
    assert world.journal("person.changed") == [DEVELOPER]


def test_the_last_day_ends_access_at_the_hour_from_the_policy(world: World) -> None:
    world.change_hr("E5", last_day=date(2026, 12, 25))
    assert world.sync().leaving == [DEVELOPER]
    person = world.person(DEVELOPER)
    assert person.closes_at == datetime(2026, 12, 25, 16, 0, tzinfo=UTC)  # 18:00 in Kyiv
    assert not person.has_left(world.now)
    assert "працює до 25.12.2026 18:00" in world.told("#it-desk")[0]
    assert "Подбайте про передачу справ" in world.told(OWNER)[0]


def test_a_withdrawn_last_day_keeps_the_access(world: World) -> None:
    world.change_hr("E5", last_day=date(2026, 12, 25))
    world.sync()
    world.change_hr("E5", last_day=None)
    assert world.sync().staying == [DEVELOPER]
    assert world.person(DEVELOPER).closes_at is None


def test_somebody_who_is_missing_from_the_table_has_left(world: World) -> None:
    del world.hr.people["E7"]
    assert world.sync().leaving == [SELLER]
    assert world.person(SELLER).has_left(world.now)


def test_a_table_without_two_people_at_once_is_not_believed(world: World) -> None:
    del world.hr.people["E7"], world.hr.people["E5"]
    with pytest.raises(SyncRefused, match="одразу втратили б 2 з 7 людей"):
        world.sync()
    assert not world.person(SELLER).has_left(world.now)
    assert set(world.sync(confirmed=True).leaving) == {DEVELOPER, SELLER}


def test_an_empty_table_is_not_believed_even_when_confirmed(world: World) -> None:
    world.hr.people.clear()
    with pytest.raises(SyncRefused, match="порожня"):
        world.sync(confirmed=True)


def test_people_who_left_before_the_first_import_are_not_a_mass_leaving(world: World) -> None:
    for number in range(20, 30):
        gone = hr_row(number, f"Колишній Працівник-{number}", "ІТ", "Інженер")
        world.hr.people[f"E{number}"] = replace(gone, last_day=date(2025, 1, 31))
    result = world.sync()
    assert len(result.joined) == 10
    assert result.leaving == []
    assert world.told("#it-desk") == []


def test_a_return_with_a_new_start_date_opens_the_access_again(world: World) -> None:
    world.change_hr("E5", last_day=date(2026, 12, 1))
    world.sync()
    world.change_hr("E5", last_day=None, start_date=date(2026, 12, 21))
    assert world.sync().staying == [DEVELOPER]
    person = world.person(DEVELOPER)
    assert (person.start_date, person.last_day) == (date(2026, 12, 21), None)


def test_one_address_for_two_people_stops_the_sync_and_names_both(world: World) -> None:
    world.hr.people["E8"] = replace(
        hr_row(8, "Нова Людина", "ІТ", "Інженер"), email="PETRO.rozrobnyk@test.example"
    )
    with pytest.raises(SyncRefused, match="є і в E5, і в E8"):
        world.sync()
    assert Person.objects.count() == 7


def test_a_changed_address_must_not_be_somebody_elses(world: World) -> None:
    world.change_hr("E5", email="petro@test.example")
    world.sync()
    assert world.person(DEVELOPER).email == "petro@test.example"
    del world.hr.people["E5"]
    world.change_hr("E7", email="Petro@test.example")
    with pytest.raises(SyncRefused, match="E5"):
        world.sync()


def test_nobody_is_closed_twice(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    people.close_at_once(operator, settled.company, DEVELOPER, "звільнено", settled.now)
    with pytest.raises(DeskError, match="вже закрито"):
        people.close_at_once(operator, settled.company, DEVELOPER, "ще раз", settled.now)


def test_closing_at_once_does_not_wait_for_the_hr_table(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    people.close_at_once(operator, settled.company, DEVELOPER, "звільнено сьогодні", settled.now)
    assert settled.person(DEVELOPER).has_left(settled.now)
    settled.sync()  # the table still says that this person works here
    assert settled.person(DEVELOPER).has_left(settled.now)
    assert settled.last_run("access").outcome == "asked"


@pytest.mark.parametrize(
    ("login", "reason", "error", "message"),
    [
        (DEVELOPER, " ", DeskError, "Напишіть, чому"),
        ("nobody.here", "бо так", NotFound, "немає в реєстрі"),
        (OPERATOR, "бо так", DeskError, "Свій доступ"),
    ],
)
def test_closing_at_once_is_refused(
    settled: World, login: str, reason: str, error: type[DeskError], message: str
) -> None:
    with pytest.raises(error, match=message):
        people.close_at_once(settled.actor(OPERATOR), settled.company, login, reason, settled.now)


def test_only_an_operator_closes_people(settled: World) -> None:
    with pytest.raises(NotAllowed, match="лише оператор"):
        people.close_at_once(
            settled.actor(OWNER), settled.company, DEVELOPER, "бо так", settled.now
        )
