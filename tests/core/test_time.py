from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from accessops.core.timetable import parse
from accessops.core.triage import Severity, triage
from accessops.core.worktime import WorkWeek

KYIV = ZoneInfo("Europe/Kyiv")
WEEK = WorkWeek(KYIV, frozenset(range(5)), time(9), time(18), frozenset({date(2027, 1, 1)}))


def kyiv(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=KYIV)


def test_working_days_skip_weekends_and_days_off() -> None:
    # Thursday, then Friday the 1st is a day off, then a weekend.
    assert WEEK.end_of_day(kyiv("2026-12-31T10:00"), 1) == kyiv("2027-01-04T18:00")
    assert WEEK.end_of_day(kyiv("2026-12-21T23:30"), 4) == kyiv("2026-12-25T18:00")
    assert WEEK.end_of_day(kyiv("2026-12-29T03:00"), 1) == kyiv("2026-12-30T18:00")
    with pytest.raises(ValueError, match="at least one working day"):
        WEEK.end_of_day(kyiv("2026-12-21T10:00"), 0)


MOMENTS = st.datetimes(
    datetime(2026, 1, 1),  # noqa: DTZ001 - Hypothesis takes naive bounds and adds the zone
    datetime(2028, 12, 31),  # noqa: DTZ001
    timezones=st.just(UTC),
)
WORKING = st.integers(0, 5000).map(lambda minutes: timedelta(minutes=minutes))


@pytest.mark.parametrize(
    ("start", "hours", "expected"),
    [
        ("2026-12-28T10:00", 4, "2026-12-28T14:00"),
        ("2026-12-28T16:00", 4, "2026-12-29T11:00"),
        ("2026-12-25T17:00", 2, "2026-12-28T10:00"),  # Friday evening into Monday
        ("2026-12-26T12:00", 1, "2026-12-28T10:00"),  # Saturday
        ("2026-12-31T17:00", 2, "2027-01-04T10:00"),  # over a day off and a weekend
        ("2026-12-28T07:00", 0, "2026-12-28T09:00"),  # nothing happens before opening
        ("2026-12-28T09:00", 9, "2026-12-28T18:00"),  # exactly one day
        ("2026-12-28T18:00", 0, "2026-12-29T09:00"),  # closed at the very moment of closing
    ],
)
def test_time_is_counted_in_open_hours(start: str, hours: int, expected: str) -> None:
    assert WEEK.add(kyiv(start), timedelta(hours=hours)) == kyiv(expected)


def test_the_clock_change_does_not_move_opening_time() -> None:
    # Kyiv changes its clocks on Sunday 28 March 2027.
    assert WEEK.add(kyiv("2027-03-26T17:00"), timedelta(hours=2)) == kyiv("2027-03-29T10:00")


@pytest.mark.parametrize(
    ("day", "count", "expected"),
    [
        (date(2026, 12, 25), 0, date(2026, 12, 25)),
        (date(2026, 12, 25), 1, date(2026, 12, 24)),
        (date(2026, 12, 28), 1, date(2026, 12, 25)),  # Monday's newcomer is ready on Friday
        (date(2026, 12, 28), 2, date(2026, 12, 24)),
        (date(2026, 12, 27), 1, date(2026, 12, 25)),  # somebody starts on a Sunday
        (date(2027, 1, 4), 1, date(2026, 12, 31)),  # over a day off and a weekend
    ],
)
def test_working_days_are_counted_backwards_too(day: date, count: int, expected: date) -> None:
    assert WEEK.workday_before(day, count) == expected


def test_a_day_opens_at_the_companys_own_hour() -> None:
    assert WEEK.opening(date(2026, 12, 28)) == datetime(2026, 12, 28, 7, tzinfo=UTC)
    assert WEEK.opening(date(2026, 7, 1)) == datetime(2026, 7, 1, 6, tzinfo=UTC)


@pytest.mark.parametrize(
    ("moment", "is_open"),
    [
        ("2026-12-28T09:00", True),
        ("2026-12-28T17:59", True),
        ("2026-12-28T18:00", False),
        ("2026-12-27T12:00", False),
        ("2027-01-01T12:00", False),
    ],
)
def test_open_hours(moment: str, is_open: bool) -> None:
    assert WEEK.is_open(kyiv(moment)) is is_open


@given(moment=MOMENTS, working=WORKING)
def test_adding_and_measuring_agree(moment: datetime, working: timedelta) -> None:
    end = WEEK.add(moment, working)
    assert end >= moment
    assert WEEK.between(moment, end) == working


@given(moment=MOMENTS, first=WORKING, second=WORKING)
def test_working_time_adds_up(moment: datetime, first: timedelta, second: timedelta) -> None:
    if second:
        assert WEEK.add(WEEK.add(moment, first), second) == WEEK.add(moment, first + second)


def test_measuring_backwards_is_nothing_and_negative_time_is_refused() -> None:
    assert WEEK.between(kyiv("2026-12-28T12:00"), kyiv("2026-12-28T10:00")) == timedelta(0)
    with pytest.raises(ValueError, match="cannot be negative"):
        WEEK.add(kyiv("2026-12-28T12:00"), timedelta(minutes=-1))


@pytest.mark.parametrize(
    ("days", "opens", "closes", "message"),
    [
        (frozenset[int](), time(9), time(18), "at least one"),
        (frozenset({7}), time(9), time(18), "from 0"),
        (frozenset({0}), time(18), time(9), "before it closes"),
        (frozenset({0}), time(9), time(9), "before it closes"),
    ],
)
def test_an_impossible_week_is_refused(
    days: frozenset[int], opens: time, closes: time, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        WorkWeek(KYIV, days, opens, closes)


def test_a_company_may_work_every_day() -> None:
    week = WorkWeek(KYIV, frozenset(range(7)), time(9), time(18))
    assert week.is_workday(date(2026, 12, 27))


@pytest.mark.parametrize(
    ("text", "now", "slot"),
    [
        ("every 1 min", "2026-12-28T10:07", "2026-12-28T10:07"),
        ("every 15 min", "2026-12-28T10:07", "2026-12-28T10:00"),
        ("every 1440 min", "2026-12-28T10:07", "2026-12-28T02:00"),  # midnight in UTC
        ("day 28 10:00", "2026-12-28T10:07", "2026-12-28T10:00"),
        ("daily 02:00", "2026-12-28T01:59", "2026-12-27T02:00"),
        ("daily 02:00", "2026-12-28T02:00", "2026-12-28T02:00"),
        ("workdays 09:05", "2026-12-27T12:00", "2026-12-25T09:05"),
        ("workdays 09:05", "2027-01-02T12:00", "2026-12-31T09:05"),
        ("mon 10:00", "2026-12-28T09:00", "2026-12-21T10:00"),
        ("day 1 10:00", "2026-12-28T09:00", "2026-12-01T10:00"),
        # 1 January is a day off and the 2nd and 3rd are a weekend.
        ("quarter 10:00", "2027-01-04T10:00", "2027-01-04T10:00"),
        ("quarter 10:00", "2027-01-04T09:59", "2026-10-01T10:00"),
    ],
)
def test_the_latest_slot(text: str, now: str, slot: str) -> None:
    timetable = parse(text)
    assert timetable.text == text
    assert timetable.latest_slot(kyiv(now), WEEK) == kyiv(slot)


TIMETABLES = st.sampled_from(
    ["every 7 min", "daily 03:30", "workdays 09:05", "sun 03:30", "day 28 23:59", "quarter 10:00"]
)


@given(text=TIMETABLES, now=MOMENTS, later=WORKING)
def test_slots_never_go_back_and_a_slot_is_its_own_latest(
    text: str, now: datetime, later: timedelta
) -> None:
    timetable = parse(text)
    slot = timetable.latest_slot(now, WEEK)
    assert slot <= now
    assert timetable.latest_slot(slot, WEEK) == slot
    assert timetable.latest_slot(now + later, WEEK) >= slot


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("hourly", "is not a timetable"),
        ("every 0 min", "from 1 to 1440"),
        ("every 1441 min", "from 1 to 1440"),
        ("daily 25:00", "not a time of day"),
        ("day 29 10:00", "'day 29 10:00': a day from 1 to 28"),
        ("day 0 10:00", "from 1 to 28"),
        ("daily 9:00", "is not a timetable"),
        ("Mon 10:00", "is not a timetable"),
        ("", "is not a timetable"),
    ],
)
def test_a_timetable_that_cannot_be_read_is_an_error(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse(text)


def test_a_slot_that_never_comes_is_an_error() -> None:
    # A company that has taken the whole year off.
    closed = frozenset(date(2026, 1, 1) + timedelta(days=day) for day in range(800))
    week = WorkWeek(KYIV, frozenset({0}), time(9), time(18), closed)
    with pytest.raises(ValueError, match="has not come up once in a year"):
        parse("workdays 09:00").latest_slot(kyiv("2027-12-28T10:00"), week)


PROMISES = {
    Severity.CRITICAL: timedelta(minutes=15),
    Severity.WARNING: timedelta(hours=4),
    Severity.INFO: timedelta(hours=9),
}


@pytest.mark.parametrize(
    ("severity", "opened", "respond_by", "on_call"),
    [
        (Severity.CRITICAL, "2026-12-28T10:00", "2026-12-28T10:15", False),
        (Severity.CRITICAL, "2026-12-28T17:50", "2026-12-29T09:05", False),
        (Severity.CRITICAL, "2026-12-28T03:00", "2026-12-28T03:15", True),
        (Severity.CRITICAL, "2026-12-27T12:00", "2026-12-27T12:15", True),
        (Severity.WARNING, "2026-12-25T17:00", "2026-12-28T12:00", False),
        (Severity.INFO, "2026-12-28T10:00", "2026-12-29T10:00", False),
    ],
)
def test_a_critical_alert_at_night_goes_to_the_engineer_on_call(
    severity: Severity, opened: str, respond_by: str, on_call: bool
) -> None:
    answer = triage(severity, kyiv(opened), WEEK, PROMISES)
    assert answer.respond_by == kyiv(respond_by)
    assert answer.wake_on_call is on_call
