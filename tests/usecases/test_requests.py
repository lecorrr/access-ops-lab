"""Who may ask, who decides, and what follows from the decision."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError

from accessops.registers.models import AccessRequest, Approval, Grant, ServiceRequest
from accessops.usecases import requests
from accessops.usecases.base import DeskError, NotAllowed, NotFound
from accessops.usecases.requests import Ask, Wish
from tests.world import (
    DEPUTY,
    DEVELOPER,
    OPERATOR,
    OWNER,
    SECURITY,
    SECURITY_DEPUTY,
    SELLER,
    World,
)

ADMIN = Ask("code", "admin", 5, "перенести репозиторії")


def ask(world: World, who: str, for_whom: str, wanted: Ask) -> AccessRequest:
    return requests.ask_for_access(world.actor(who), world.company, for_whom, wanted, world.now)


def decide(
    world: World, who: str, request: AccessRequest, agreed: bool = True, comment: str = ""
) -> AccessRequest:
    return requests.decide(world.actor(who), world.company, request.pk, agreed, comment, world.now)


def test_admin_rights_need_two_different_people_and_run_out(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    assert request.status == "waiting"
    assert {OWNER, DEPUTY, SECURITY, SECURITY_DEPUTY} == {
        login for login in (OWNER, DEPUTY, SECURITY, SECURITY_DEPUTY) if settled.told(login)
    }
    decide(settled, OWNER, request)
    assert settled.roles(DEVELOPER) & {"code:admin"} == set()
    assert decide(settled, SECURITY, request).status == "approved"
    grant = Grant.objects.get(role="admin")
    assert grant.expires_at == settled.now + timedelta(days=5)
    assert settled.last_run("access").outcome == "asked"

    settled.reconcile("code")
    assert settled.code.account(DEVELOPER).role == "admin"
    settled.later(days=5)
    settled.bring_up_to_date()
    settled.reconcile("code")
    assert settled.code.account(DEVELOPER).role == "developer"
    assert any("закінчився" in text for text in settled.told(DEVELOPER))


def test_the_answer_is_promised_in_working_hours(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    # Asked on Wednesday at 10:00, eight working hours: the same day at 18:00.
    assert request.answer_by == settled.now + timedelta(hours=8)


def test_a_role_that_needs_nobody_is_given_at_once(settled: World) -> None:
    settled.change_hr("E7", department="Гості")
    settled.sync()
    Grant.objects.filter(person__login=SELLER, service="chat").delete()
    request = ask(settled, SELLER, SELLER, Ask("chat", "member", None, "спільний канал"))
    assert request.status == "approved"
    assert "chat:member" in settled.roles(SELLER)


def test_a_second_request_prolongs_the_first(settled: World) -> None:
    for days in (3, 7):
        request = ask(settled, DEVELOPER, DEVELOPER, Ask("code", "admin", days, "міграція"))
        decide(settled, OWNER, request)
        decide(settled, SECURITY, request)
    first, second = Grant.objects.filter(role="admin").order_by("id")
    assert first.closed_because == f"замінено заявкою №{second.request_id}"
    assert second.expires_at == settled.now + timedelta(days=7)


@pytest.mark.parametrize(
    ("who", "for_whom", "wanted", "error", "message"),
    [
        (DEVELOPER, SELLER, ADMIN, NotFound, "для себе або для своєї команди"),
        (DEVELOPER, "nobody.here", ADMIN, NotFound, "для себе або для своєї команди"),
        (DEVELOPER, DEVELOPER, Ask("nope", "admin", 1, "х"), NotFound, "немає в реєстрі"),
        (DEVELOPER, DEVELOPER, Ask("code", "king", 1, "х"), NotFound, "немає ролі"),
        (DEVELOPER, DEVELOPER, Ask("code", "admin", 1, " "), DeskError, "для чого"),
        (DEVELOPER, DEVELOPER, Ask("code", "admin", None, "х"), DeskError, "лише на строк"),
        (DEVELOPER, DEVELOPER, Ask("code", "admin", 15, "х"), DeskError, "не довше ніж на 14"),
        (DEVELOPER, DEVELOPER, Ask("code", "admin", 0, "х"), DeskError, "щонайменше на один"),
        (DEVELOPER, DEVELOPER, Ask("code", "developer", None, "х"), DeskError, "вже є|уже є"),
        # The owner asks for the deputy: nobody who could speak for the service is left.
        (OWNER, DEPUTY, ADMIN, DeskError, "Нікому погодити"),
    ],
)
def test_a_request_that_cannot_be_is_refused(
    settled: World, who: str, for_whom: str, wanted: Ask, error: type[DeskError], message: str
) -> None:
    with pytest.raises(error, match=message):
        ask(settled, who, for_whom, wanted)
    assert not AccessRequest.objects.exists()


def test_a_manager_asks_for_their_team(settled: World) -> None:
    request = ask(settled, OWNER, SELLER, Ask("crm", "admin", 2, "підміна у відпустці"))
    # The owner of the CRM is the one who asks, so the deputy decides.
    assert settled.told(OWNER) == []
    with pytest.raises(NotAllowed, match="не за вами"):
        decide(settled, OWNER, request)
    decide(settled, OPERATOR, request)
    assert decide(settled, SECURITY, request).status == "approved"


def test_the_same_request_does_not_wait_twice(settled: World) -> None:
    ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    with pytest.raises(DeskError, match="вже чекає"):
        ask(settled, DEVELOPER, DEVELOPER, ADMIN)


def test_nobody_decides_on_their_own_request(settled: World) -> None:
    request = ask(settled, OWNER, OWNER, ADMIN)
    with pytest.raises(NotAllowed, match="не за вами"):
        decide(settled, OWNER, request)


def test_the_database_refuses_a_decision_on_ones_own_access_too(settled: World) -> None:
    request = ask(settled, OWNER, OWNER, ADMIN)
    with pytest.raises(IntegrityError, match="approvals_not_for_oneself"):
        Approval.objects.create(
            request=request, for_person=request.person, voice="owner",
            decided_by=request.person, agreed=True, decided_at=settled.now,
        )  # fmt: skip


def test_one_person_does_not_speak_with_two_voices(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    decide(settled, OWNER, request)
    with pytest.raises(NotAllowed):
        decide(settled, OWNER, request)


def test_a_refusal_is_explained_and_final(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    with pytest.raises(DeskError, match="чому відмовляєте"):
        decide(settled, OWNER, request, agreed=False)
    decide(settled, OWNER, request, agreed=False, comment="є роль слабша")
    assert settled.told(DEVELOPER)[-1].endswith("є роль слабша")
    with pytest.raises(DeskError, match="вже є рішення"):
        decide(settled, SECURITY, request)
    assert not Grant.objects.filter(role="admin").exists()


def test_nothing_is_decided_about_somebody_who_has_left(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    settled.change_hr("E5", last_day=settled.now.date() - timedelta(days=1))
    settled.sync()
    with pytest.raises(DeskError, match="більше не працює"):
        decide(settled, OWNER, request)
    with pytest.raises(DeskError, match="більше не працює"):
        ask(settled, OWNER, DEVELOPER, ADMIN)


def test_a_request_that_is_decided_cannot_be_withdrawn(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    decide(settled, OWNER, request, agreed=False, comment="ні")
    with pytest.raises(DeskError, match="вже є рішення"):
        requests.withdraw(settled.actor(DEVELOPER), request.pk, settled.now)


def test_a_strangers_request_cannot_be_withdrawn(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    with pytest.raises(NotFound):
        requests.withdraw(settled.actor(SELLER), request.pk, settled.now)
    assert requests.withdraw(settled.actor(DEVELOPER), request.pk, settled.now).status == (
        "withdrawn"
    )


def test_a_leavers_requests_are_withdrawn(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    del settled.hr.people["E5"]
    settled.sync()
    settled.bring_up_to_date()
    request.refresh_from_db()
    assert request.status == "withdrawn"


def test_everybody_sees_the_requests_that_concern_them(settled: World) -> None:
    request = ask(settled, DEVELOPER, DEVELOPER, ADMIN)
    sees = {
        login
        for login in (DEVELOPER, OWNER, DEPUTY, SECURITY, OPERATOR, SELLER)
        if request in requests.visible_requests(settled.actor(login), settled.company)
    }
    assert sees == {DEVELOPER, OWNER, DEPUTY, SECURITY, OPERATOR}


# --- new services

BOARD = Wish("Дошка", "планувати спринти", "", "internal", 12, Decimal("9.00"), "USD")


def test_a_new_service_goes_from_a_wish_to_the_register(settled: World) -> None:
    wish = requests.ask_for_service(settled.actor(DEVELOPER), settled.company, BOARD, settled.now)
    assert "Просять новий сервіс «Дошка»" in settled.told(SECURITY)[0]
    security = settled.actor(SECURITY)
    requests.decide_on_service(security, settled.company, wish.pk, True, "", settled.now)
    operator = settled.actor(OPERATOR)
    with pytest.raises(NotFound, match="немає в реєстрі"):
        requests.mark_registered(operator, settled.company, wish.pk, "board", settled.now)
    done = requests.mark_registered(operator, settled.company, wish.pk, "crm", settled.now)
    assert (done.status, done.service) == ("registered", "crm")
    with pytest.raises(DeskError, match="на іншому кроці"):
        requests.mark_registered(operator, settled.company, wish.pk, "crm", settled.now)


def test_only_security_decides_on_services_and_not_on_its_own_wish(settled: World) -> None:
    wish = requests.ask_for_service(settled.actor(SECURITY), settled.company, BOARD, settled.now)
    for login, message in ((OPERATOR, "погоджує безпека"), (SECURITY, "хтось інший")):
        with pytest.raises(NotAllowed, match=message):
            requests.decide_on_service(
                settled.actor(login), settled.company, wish.pk, True, "", settled.now
            )
    done = requests.decide_on_service(
        settled.actor(SECURITY_DEPUTY), settled.company, wish.pk, False, "є схожий", settled.now
    )
    assert done.status == ServiceRequest.Status.REFUSED


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"name": " "}, "що це за сервіс"),
        ({"data": "secret"}, "які дані"),
        ({"currency": "GBP"}, "немає облікового курсу"),
        ({"monthly_price": Decimal("9.001")}, "двома знаками"),
    ],
)
def test_a_wish_that_says_too_little_is_refused(
    settled: World, changes: dict[str, object], message: str
) -> None:
    from dataclasses import replace

    wish = replace(BOARD, **changes)  # type: ignore[arg-type]  # the cases name real fields
    with pytest.raises(DeskError, match=message):
        requests.ask_for_service(settled.actor(DEVELOPER), settled.company, wish, settled.now)
