from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from accessops.core.access import Account
from accessops.core.backups import Mismatch, Snapshot, differences, judge, next_to_drill
from accessops.core.deadlines import Audience, Ladder, Reminder, days_left
from accessops.core.logins import LOGIN, login_for
from accessops.core.money import Money
from accessops.core.rotation import Held, RotationDue, Why, rotation_due
from accessops.core.seats import Plan, audit, is_idle

NOW = datetime(2026, 12, 28, 10, tzinfo=UTC)
DAY = timedelta(days=1)
LADDER = Ladder((30, 14, 7, 3, 1, 0), deputy_from=7, everyone_from=1)


@pytest.mark.parametrize(
    ("amount", "text"),
    [
        ("0.00", "0,00"),
        ("999.5", "999,50"),
        ("43333.47", "43 333,47"),
        ("-1234567.1", "-1 234 567,10"),
    ],
)
def test_money_is_written_as_people_here_write_it(amount: str, text: str) -> None:
    assert str(uah(amount)) == f"{text} UAH".replace(" ", "\u00a0")


def uah(amount: str) -> Money:
    return Money(Decimal(amount), "UAH")


# --- reminders


@given(start=st.integers(-3, 90))
def test_every_rung_is_reminded_of_once_as_the_end_comes_closer(start: int) -> None:
    sent: list[int] = []
    for left in range(start, -10, -1):
        reminder = LADDER.next_reminder(left, sent)
        if reminder:
            assert left <= reminder.rung
            sent.append(reminder.rung)
    first = min((rung for rung in LADDER.rungs if start <= rung), default=30)
    assert sent == [rung for rung in LADDER.rungs if rung <= first]


@pytest.mark.parametrize(
    ("left", "reminder"),
    [
        (31, None),
        (30, Reminder(30, Audience.OWNER)),
        (14, Reminder(14, Audience.OWNER)),
        (7, Reminder(7, Audience.OWNER_AND_DEPUTY)),
        (2, Reminder(3, Audience.OWNER_AND_DEPUTY)),
        (1, Reminder(1, Audience.EVERYONE_CONCERNED)),
        (-5, Reminder(0, Audience.EVERYONE_CONCERNED)),
    ],
)
def test_more_people_hear_about_it_as_it_gets_closer(left: int, reminder: Reminder | None) -> None:
    assert LADDER.next_reminder(left, ()) == reminder


@pytest.mark.parametrize(
    ("rungs", "deputy", "everyone", "message"),
    [
        ((), 1, 1, "earliest to the latest"),
        ((7, 14), 7, 1, "earliest to the latest"),
        ((7, 7, 1), 7, 1, "without repeats"),
        ((7, -1), 7, 1, "too late"),
        ((7, 1), 1, 7, "before everyone"),
    ],
)
def test_a_ladder_that_makes_no_sense_is_refused(
    rungs: tuple[int, ...], deputy: int, everyone: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        Ladder(rungs, deputy, everyone)


def test_days_are_counted_on_the_calendar_in_kyiv() -> None:
    kyiv = ZoneInfo("Europe/Kyiv")
    ends = datetime(2026, 12, 28, 23, tzinfo=UTC)  # already the 29th in Kyiv
    assert days_left(ends, datetime(2026, 12, 28, 21, tzinfo=UTC), kyiv) == 1
    assert days_left(ends, datetime(2026, 12, 28, 22, 30, tzinfo=UTC), kyiv) == 0
    assert days_left(ends, datetime(2026, 12, 30, 12, tzinfo=UTC), kyiv) == -1


# --- money and seats


def test_money_is_exact_and_keeps_its_currency() -> None:
    assert uah("10.10") + uah("0.20") == uah("10.30")
    assert uah("99.99").times(3) == uah("299.97")
    assert uah("100").per_month(12) == uah("8.33")
    assert Money(Decimal("12.50"), "USD").to("UAH", {"USD": Decimal("41.55")}) == uah("519.38")
    assert uah("5").to("UAH", {}) == uah("5")


@pytest.mark.parametrize(
    ("amount", "currency", "message"),
    [
        ("1.005", "UAH", "two decimals"),
        ("NaN", "UAH", "two decimals"),
        ("Infinity", "UAH", "two decimals"),
        ("1", "грн", "not a currency code"),
        ("1", "UAHH", "not a currency code"),
        ("1", "U1H", "not a currency code"),
    ],
)
def test_money_that_is_not_money_is_refused(amount: str, currency: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Money(Decimal(amount), currency)


def test_currencies_do_not_mix_by_accident() -> None:
    with pytest.raises(ValueError, match="cannot add USD to UAH"):
        uah("1") + Money(Decimal(1), "USD")
    with pytest.raises(ValueError, match="no accounting rate for EUR"):
        Money(Decimal(1), "EUR").to("UAH", {"USD": Decimal(41)})


def seat(login: str, last_seen: datetime | None = NOW, active: bool = True) -> Account:
    return Account(login, login, "", "member", active, last_seen)


def test_the_audit_counts_free_and_idle_seats() -> None:
    accounts = [seat("a"), seat("b"), seat("c", NOW - 60 * DAY)]
    result = audit(Plan(uah("120"), 12, 5), accounts, [accounts[2]])
    assert (result.used, result.free, result.over) == (3, 2, 0)
    assert result.monthly == uah("50")
    assert result.saving == uah("30")  # two free seats and one idle, 10 a month each


def test_more_accounts_than_seats_is_visible() -> None:
    result = audit(Plan(uah("10"), 1, 1), [seat("a"), seat("b")], [])
    assert (result.free, result.over, result.saving) == (0, 1, uah("0"))


def test_with_one_price_for_everybody_an_idle_account_saves_nothing() -> None:
    result = audit(Plan(uah("900"), 1, None), [seat("a")], [seat("a")])
    assert (result.free, result.over, result.monthly, result.saving) == (0, 0, uah("900"), uah("0"))


@pytest.mark.parametrize(
    ("account", "known_since", "idle"),
    [
        (seat("a", NOW - 45 * DAY), None, True),
        (seat("a", NOW - 44 * DAY), NOW - 400 * DAY, False),
        (seat("a", None), NOW - 45 * DAY, True),
        (seat("a", None), NOW - 1 * DAY, False),
        (seat("a", None), None, False),
        (seat("a", NOW - 400 * DAY, active=False), None, False),
    ],
)
def test_idle_means_nobody_signed_in_for_long_enough(
    account: Account, known_since: datetime | None, idle: bool
) -> None:
    assert is_idle(account, known_since, NOW, 45 * DAY) is idle


# --- rotation


def due(rotated: datetime | None, *history: Held) -> RotationDue | None:
    return rotation_due(rotated_at=rotated, max_age=90 * DAY, history=history, now=NOW)


def test_a_credential_that_was_never_rotated_is_due() -> None:
    assert due(None) == RotationDue(Why.NEVER, None)


def test_age_makes_it_due_on_the_day() -> None:
    assert due(NOW - 89 * DAY) is None
    assert due(NOW - 90 * DAY) == RotationDue(Why.AGE, NOW)


def test_it_is_due_as_soon_as_someone_who_knew_it_has_left() -> None:
    gone = Held("ivan", NOW - 50 * DAY, NOW - 2 * DAY)
    also = Held("anna", NOW - 50 * DAY, NOW - 1 * DAY)
    assert due(NOW - 10 * DAY, gone, also, Held("olha", NOW - 50 * DAY, None)) == RotationDue(
        Why.SOMEONE_LEFT, NOW - 2 * DAY, ("anna", "ivan")
    )


@pytest.mark.parametrize(
    "history",
    [
        [Held("ivan", NOW - 50 * DAY, NOW - 10 * DAY)],  # left as it was rotated
        [Held("ivan", NOW - 50 * DAY, NOW + DAY)],  # access still runs
        [Held("ivan", NOW - 50 * DAY, NOW - 3 * DAY), Held("ivan", NOW - DAY, None)],  # is back
    ],
)
def test_people_who_do_not_know_the_current_value_or_still_may_do_not_count(
    history: list[Held],
) -> None:
    assert due(NOW - 10 * DAY, *history) is None


# --- backups


def snapshot(days_ago: float, size: int = 1000) -> Snapshot:
    return Snapshot(f"{days_ago}", NOW - days_ago * DAY, size)


def test_a_fresh_backup_of_the_usual_size_is_good() -> None:
    state = judge([snapshot(2), snapshot(0.5, 900), snapshot(1)], NOW, DAY, 0.5)
    assert state.good
    assert state.latest == snapshot(0.5, 900)


def test_no_backup_an_old_one_and_a_shrunken_one_are_not() -> None:
    assert not judge([], NOW, DAY, 0.5).good
    assert judge([snapshot(1.1)], NOW, DAY, 0.5).too_old
    assert not judge([snapshot(1)], NOW, DAY, 0.5).too_old
    assert judge([snapshot(2), snapshot(1), snapshot(0.1, 499)], NOW, DAY, 0.5).shrank
    assert not judge([snapshot(2), snapshot(1), snapshot(0.1, 500)], NOW, DAY, 0.5).shrank


def test_one_odd_night_does_not_move_what_is_normal() -> None:
    history = [snapshot(4), snapshot(3, 10), snapshot(2), snapshot(0.1, 400)]
    assert judge(history, NOW, DAY, 0.5).shrank


def test_a_restore_is_compared_name_by_name() -> None:
    expected = {"users": "12", "posts": "7", "teams": "1"}
    assert differences(expected, dict(expected)) == ()
    assert differences(expected, {"users": "11", "posts": "7", "extra": "3"}) == (
        Mismatch("extra", None, "3"),
        Mismatch("teams", "1", None),
        Mismatch("users", "12", "11"),
    )


def test_the_next_drill_is_the_one_proved_longest_ago() -> None:
    assert next_to_drill({}) is None
    assert next_to_drill({"a": NOW, "b": NOW - DAY}) == "b"
    assert next_to_drill({"a": NOW - 9 * DAY, "b": None, "c": None}) == "b"


# --- logins


@pytest.mark.parametrize(
    ("name", "login"),
    [
        ("Оксана Гриценко", "oksana.hrytsenko"),
        ("Юрій Згорський", "yurii.zghorskyi"),
        ("Єва Щербак", "yeva.shcherbak"),
        ("Ілля Мар'яненко", "illia.marianenko"),
        ("Їжак Ґалаґан", "yizhak.galagan"),
        ("Ірина Петрівна Нечуй-Левицька", "iryna.nechui-levytska"),
        ("Zoë Müller", "zoe.muller"),
    ],
)
def test_logins_follow_the_official_romanisation(name: str, login: str) -> None:
    assert login_for(name) == login
    assert LOGIN.fullmatch(login)


@pytest.mark.parametrize("name", ["", "Оксана", "Оксана !!!"])
def test_a_name_without_two_parts_gives_no_login(name: str) -> None:
    with pytest.raises(ValueError, match="needs a first and a last name"):
        login_for(name)
