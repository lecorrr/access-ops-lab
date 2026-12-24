"""The quarterly review: only what deserves a look, decided by somebody else, signed once."""

from datetime import UTC, datetime, timedelta

import pytest

from accessops.registers.models import (
    Finding,
    Grant,
    JournalEntry,
    Person,
    Review,
    ReviewItem,
    StandardException,
)
from accessops.usecases import reviews
from accessops.usecases.base import DeskError, NotAllowed, NotFound
from accessops.usecases.register_checks import check_registers
from tests.world import DEPUTY, DEVELOPER, OPERATOR, OWNER, SECURITY, World


@pytest.fixture
def code_review(settled: World) -> Review:
    reviews.open_reviews(settled.actor(OPERATOR), settled.company, settled.now)
    return Review.objects.get(service="code")


def items(review: Review) -> dict[str, ReviewItem]:
    return {item.person.login: item for item in review.items.select_related("person")}


def test_a_review_opens_once_a_quarter_for_every_service_with_accounts(settled: World) -> None:
    operator = settled.actor(OPERATOR)
    opened = reviews.open_reviews(operator, settled.company, settled.now)
    assert [review.service for review in opened] == ["code", "crm", "login"]
    assert opened[0].period == "2026-Q4"
    assert reviews.open_reviews(operator, settled.company, settled.now) == []
    settled.later(days=10)
    assert reviews.open_reviews(operator, settled.company, settled.now)[0].period == "2027-Q1"


def test_what_everybody_gets_is_not_put_to_the_reviewer(settled: World) -> None:
    reviews.open_reviews(settled.actor(OPERATOR), settled.company, settled.now)
    assert not Review.objects.filter(service="chat").exists(), "nobody has more than the usual"
    assert JournalEntry.objects.get(action="review.not_needed").subject == "chat"
    assert set(items(Review.objects.get(service="login"))) == {
        SECURITY, "tamara.bezpechna", OPERATOR,
    }  # fmt: skip


def test_what_is_closed_stays_closed_although_the_standard_would_give_it(
    settled: World, code_review: Review
) -> None:
    owner, deputy = settled.actor(OWNER), settled.actor(DEPUTY)
    rows = items(code_review)
    reviews.decide_item(owner, rows[DEVELOPER].pk, False, settled.now)
    reviews.decide_item(owner, rows[DEPUTY].pk, True, settled.now)
    with pytest.raises(DeskError, match="без рішення: 1"):
        reviews.sign(owner, settled.company, code_review.pk, settled.now)
    with pytest.raises(NotAllowed, match="переглядає заступник"):
        reviews.decide_item(owner, rows[OWNER].pk, True, settled.now)
    reviews.decide_item(deputy, rows[OWNER].pk, True, settled.now)
    signed = reviews.sign(owner, settled.company, code_review.pk, settled.now)

    assert signed.signed_by == OWNER
    assert Grant.objects.get(person__login=DEVELOPER, service="code").closed_because == (
        "перегляд 2026-Q4"
    )
    assert StandardException.objects.get().person.login == DEVELOPER
    # Whoever lost it hears that from us, and not from the page that no longer opens.
    assert settled.told(DEVELOPER)[-1] == (
        "Доступ «Код: розробник» закрито: перегляд 2026-Q4. Ще потрібен? Подайте заявку."
    )
    settled.bring_up_to_date()
    assert "code:developer" not in settled.roles(DEVELOPER)
    settled.reconcile("code")
    assert not settled.code.account(DEVELOPER).active


def test_a_signed_review_does_not_change(settled: World, code_review: Review) -> None:
    owner, deputy = settled.actor(OWNER), settled.actor(DEPUTY)
    rows = items(code_review)
    for login, reviewer in ((DEVELOPER, owner), (DEPUTY, owner), (OWNER, deputy)):
        reviews.decide_item(reviewer, rows[login].pk, True, settled.now)
    reviews.sign(deputy, settled.company, code_review.pk, settled.now)
    with pytest.raises(DeskError, match="уже підписано"):
        reviews.decide_item(owner, rows[DEVELOPER].pk, False, settled.now)
    with pytest.raises(DeskError, match="уже підписано"):
        reviews.sign(owner, settled.company, code_review.pk, settled.now)


def test_a_review_belongs_to_the_owner_and_the_deputy(settled: World, code_review: Review) -> None:
    item = items(code_review)[DEVELOPER]
    # The operator runs the desk and still has no say in somebody else's service.
    with pytest.raises(NotFound):
        reviews.decide_item(settled.actor(OPERATOR), item.pk, True, settled.now)
    with pytest.raises(NotFound):
        reviews.sign(settled.actor(OPERATOR), settled.company, code_review.pk, settled.now)


def test_a_review_is_late_after_ten_working_days(settled: World, code_review: Review) -> None:
    # From Wednesday the 23rd: ten working days end on Wednesday the 6th at 18:00 in Kyiv.
    assert code_review.due_at == datetime(2027, 1, 6, 16, 0, tzinfo=UTC)
    assert reviews.late_reviews(code_review.due_at) == []
    assert code_review in reviews.late_reviews(code_review.due_at + timedelta(minutes=1))


def test_a_late_review_is_a_finding_that_both_reviewers_hear_about(
    settled: World, code_review: Review
) -> None:
    after = code_review.due_at + timedelta(minutes=1)
    check_registers(settled.actor(OPERATOR), settled.company, settled.runbooks, after)
    found = Finding.objects.get(kind="review_late", service="code")
    assert found.subject == code_review.period
    for login in (OWNER, DEPUTY):
        assert any("прострочено" in text for text in settled.told(login))


def test_a_review_needs_reviewers_who_work_here(settled: World) -> None:
    settled.change_hr("E2", last_day=settled.now.date() - timedelta(days=1))
    settled.sync()
    Person.objects.filter(login=DEPUTY).update(login="renamed")
    with pytest.raises(DeskError, match="немає серед людей"):
        reviews.open_reviews(settled.actor(OPERATOR), settled.company, settled.now)


def test_access_that_ran_out_during_the_review_needs_no_second_closing(
    settled: World, code_review: Review
) -> None:
    owner, deputy = settled.actor(OWNER), settled.actor(DEPUTY)
    rows = items(code_review)
    for login, reviewer in ((DEVELOPER, owner), (DEPUTY, owner), (OWNER, deputy)):
        reviews.decide_item(reviewer, rows[login].pk, login != DEVELOPER, settled.now)
    settled.change_hr("E5", department="ІТ")
    settled.sync()
    settled.bring_up_to_date()
    reviews.sign(owner, settled.company, code_review.pk, settled.now)
    assert not StandardException.objects.exists()
