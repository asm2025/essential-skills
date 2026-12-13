from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
import tzlocal

from ws.cli import UsageError
from ws.items import Item, in_period
from ws.period import (
    PERIOD_WORDS,
    ahead_window,
    client_tz,
    resolve_period,
    upcoming_window,
    week_monday,
)

TORONTO = ZoneInfo("America/Toronto")
MON_FRI = ["mon", "tue", "wed", "thu", "fri"]
NOW = datetime(2026, 12, 10, 15, 0, tzinfo=TORONTO)


def local(y, m, d):
    return datetime(y, m, d, tzinfo=TORONTO)


def resolve(word=None, *, start=None, end=None, tz=TORONTO, work_week=MON_FRI, now=NOW):
    return resolve_period(word, start=start, end=end, tz=tz, work_week=work_week, now=now)


def utc_span(period):
    return period.end.astimezone(timezone.utc) - period.start.astimezone(timezone.utc)


def test_period_words():
    assert PERIOD_WORDS == (
        "today", "yesterday", "this-week", "last-week", "this-month", "last-month", "standup",
    )


def test_last_week_monday_start():
    p = resolve("last-week")
    assert p.start == datetime(2026, 11, 30, 0, 0, tzinfo=TORONTO)
    assert p.end == datetime(2026, 12, 7, 0, 0, tzinfo=TORONTO)
    assert p.tz == TORONTO
    assert p.workdays == [date(2026, 11, 30) + timedelta(days=i) for i in range(5)]


def test_sunday_week():
    p = resolve("last-week", work_week=["sun", "mon", "tue", "wed", "thu"])
    assert p.start == datetime(2026, 11, 29, 0, 0, tzinfo=TORONTO)
    assert p.end == datetime(2026, 12, 6, 0, 0, tzinfo=TORONTO)
    assert p.workdays == [date(2026, 11, 29) + timedelta(days=i) for i in range(5)]


def test_this_week_ends_now():
    p = resolve("this-week")
    assert p.start == datetime(2026, 12, 7, 0, 0, tzinfo=TORONTO)
    assert p.end == NOW
    assert p.workdays == [date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)]


def test_this_week_before_week_start_day():
    # Saturday with a sun..thu week: the week began on the previous Sunday.
    now = datetime(2026, 12, 12, 9, 0, tzinfo=TORONTO)
    p = resolve("this-week", work_week=["sun", "mon", "tue", "wed", "thu"], now=now)
    assert p.start == datetime(2026, 12, 6, 0, 0, tzinfo=TORONTO)


def test_today_and_yesterday():
    p = resolve("today")
    assert (p.start, p.end) == (datetime(2026, 12, 10, 0, 0, tzinfo=TORONTO), NOW)
    assert p.workdays == [date(2026, 12, 10)]
    y = resolve("yesterday")
    assert y.start == datetime(2026, 12, 9, 0, 0, tzinfo=TORONTO)
    assert y.end == datetime(2026, 12, 10, 0, 0, tzinfo=TORONTO)
    assert y.workdays == [date(2026, 12, 9)]


def test_months():
    p = resolve("this-month")
    assert p.start == datetime(2026, 12, 1, 0, 0, tzinfo=TORONTO)
    assert p.end == NOW
    last = resolve("last-month")
    assert last.start == datetime(2026, 11, 1, 0, 0, tzinfo=TORONTO)
    assert last.end == datetime(2026, 12, 1, 0, 0, tzinfo=TORONTO)
    assert len(last.workdays) == 21  # Nov 2026 has 21 Mon-Fri days


def test_last_month_across_january():
    now = datetime(2027, 1, 15, 12, 0, tzinfo=TORONTO)
    p = resolve("last-month", now=now)
    assert p.start == datetime(2026, 12, 1, 0, 0, tzinfo=TORONTO)
    assert p.end == datetime(2027, 1, 1, 0, 0, tzinfo=TORONTO)


def test_default_is_this_week():
    assert resolve(None) == resolve("this-week")


def test_dates_are_inclusive():
    p = resolve(start=date(2026, 12, 7), end=date(2026, 12, 9))
    assert p.start == datetime(2026, 12, 7, 0, 0, tzinfo=TORONTO)
    assert p.end == datetime(2026, 12, 10, 0, 0, tzinfo=TORONTO)
    assert len(p.workdays) == 3


def test_dst_week():
    p = resolve(start=date(2026, 10, 26), end=date(2026, 11, 1))
    assert p.start.utcoffset() == timedelta(hours=-4)
    assert p.end.utcoffset() == timedelta(hours=-5)
    assert p.start == datetime(2026, 10, 26, 0, 0, tzinfo=TORONTO)
    assert p.end == datetime(2026, 11, 2, 0, 0, tzinfo=TORONTO)
    # Same-zone subtraction ignores the offset change; real elapsed time is 7 days and 1 hour.
    assert utc_span(p) == timedelta(days=7, hours=1)


def test_dst_last_week():
    now = datetime(2026, 11, 4, 12, 0, tzinfo=TORONTO)
    p = resolve("last-week", now=now)
    assert p.start.isoformat() == "2026-10-26T00:00:00-04:00"
    assert p.end.isoformat() == "2026-11-02T00:00:00-05:00"
    assert len(p.workdays) == 5


def test_dst_spring_forward_day():
    p = resolve(start=date(2026, 3, 8), end=date(2026, 3, 8))
    assert utc_span(p) == timedelta(hours=23)


def test_midnight_gap_zone():
    # Havana springs forward at 00:00 -> 01:00, so midnight does not exist on 2026-03-08: the day
    # starts at the first instant that does, 01:00 (UTC-4), and lasts 23 hours.
    havana = ZoneInfo("America/Havana")
    p = resolve(start=date(2026, 3, 8), end=date(2026, 3, 8), tz=havana)
    assert p.start.isoformat() == "2026-03-08T01:00:00-04:00"
    assert p.end.isoformat() == "2026-03-09T00:00:00-04:00"
    assert utc_span(p) == timedelta(hours=23)


def test_null_zone_is_iana():
    z = client_tz({"timezone": None})
    assert isinstance(z, ZoneInfo)
    assert z.key == tzlocal.get_localzone_name()


def test_named_zone():
    assert client_tz({"timezone": "America/Toronto"}) == TORONTO
    assert client_tz({}).key == tzlocal.get_localzone_name()


def test_upcoming_window():
    friday = datetime(2026, 12, 11, 15, 0, tzinfo=TORONTO)
    start, end = upcoming_window(friday, TORONTO, MON_FRI, 0)
    assert start == friday
    assert end == datetime(2026, 12, 12, 0, 0, tzinfo=TORONTO)
    _, end1 = upcoming_window(friday, TORONTO, MON_FRI, 1)
    assert end1 == datetime(2026, 12, 15, 0, 0, tzinfo=TORONTO)
    _, end5 = upcoming_window(friday, TORONTO, MON_FRI, 5)
    assert end5 == datetime(2026, 12, 19, 0, 0, tzinfo=TORONTO)


def test_upcoming_window_with_now_at_exactly_local_midnight():
    midnight = datetime(2026, 12, 11, 0, 0, tzinfo=TORONTO)
    start, end = upcoming_window(midnight, TORONTO, MON_FRI, 0)
    assert start == midnight and end == datetime(2026, 12, 12, 0, 0, tzinfo=TORONTO)  # the whole of today
    utc_midnight = midnight.astimezone(timezone.utc)  # the same instant, given in UTC
    assert upcoming_window(utc_midnight, TORONTO, MON_FRI, 0)[1] == end


def test_today_with_now_at_exactly_local_midnight_is_an_empty_period():
    p = resolve("today", now=datetime(2026, 12, 11, 0, 0, tzinfo=TORONTO))
    assert p.start == p.end and p.workdays == []


def test_upcoming_window_converts_now_to_client_zone():
    cairo_now = datetime(2026, 12, 12, 3, 0, tzinfo=ZoneInfo("Africa/Cairo"))  # Fri 20:00 Toronto
    start, end = upcoming_window(cairo_now, TORONTO, MON_FRI, 0)
    assert start.tzinfo == TORONTO
    assert end == datetime(2026, 12, 12, 0, 0, tzinfo=TORONTO)


def test_standup_skips_weekend():
    monday = datetime(2026, 12, 7, 9, 0, tzinfo=TORONTO)
    p = resolve("standup", now=monday)
    assert p.start == datetime(2026, 12, 4, 0, 0, tzinfo=TORONTO)
    assert p.end == monday
    assert p.workdays == [date(2026, 12, 4), date(2026, 12, 7)]


def test_standup_midweek():
    p = resolve("standup")
    assert p.start == datetime(2026, 12, 9, 0, 0, tzinfo=TORONTO)
    assert p.end == NOW


def test_cross_zone_day():
    now = datetime(2026, 12, 7, 23, 0, tzinfo=TORONTO)
    p = resolve("today", now=now)
    commit = Item(
        id="git:woodgrove:r:1", source="git", kind="commit",
        start="2026-12-08T01:30:00+02:00", end=None, title="late",
    )
    assert in_period(commit, p)
    before = Item(
        id="git:woodgrove:r:2", source="git", kind="commit",
        start="2026-12-07T06:59:00+02:00", end=None, title="early",
    )
    assert not in_period(before, p)


def test_now_in_other_zone_is_converted():
    cairo_now = datetime(2026, 12, 8, 6, 0, tzinfo=ZoneInfo("Africa/Cairo"))  # Mon 23:00 Toronto
    p = resolve("today", now=cairo_now)
    assert p.start == datetime(2026, 12, 7, 0, 0, tzinfo=TORONTO)
    assert p.end.tzinfo == TORONTO


def test_week_monday():
    assert week_monday(date(2026, 12, 10)) == date(2026, 12, 7)
    assert week_monday(date(2026, 12, 7)) == date(2026, 12, 7)
    assert week_monday(date(2026, 12, 13)) == date(2026, 12, 7)


def test_from_after_to_is_usage_error():
    with pytest.raises(UsageError):
        resolve(start=date(2026, 12, 9), end=date(2026, 12, 7))


def test_bad_arguments_are_usage_errors():
    with pytest.raises(UsageError):
        resolve("fortnight")
    with pytest.raises(UsageError):
        resolve("today", start=date(2026, 12, 7), end=date(2026, 12, 8))
    with pytest.raises(UsageError):
        resolve(start=date(2026, 12, 7))


@pytest.mark.parametrize("word, end, label", [
    ("today", local(2026, 12, 12), "Fri Dec 11"),
    ("yesterday", local(2026, 12, 11), "today"),
    ("standup", local(2026, 12, 11), "today"),
    ("this-week", local(2026, 12, 19), "the week of Dec 14"),
    (None, local(2026, 12, 19), "the week of Dec 14"),
    ("last-week", local(2026, 12, 12), "the week of Dec 7"),
    ("this-month", local(2027, 2, 1), "January 2027"),
    ("last-month", local(2027, 1, 1), "December 2026"),
])
def test_ahead_window_per_period(word, end, label):
    assert ahead_window(word, start=None, end=None, tz=TORONTO, work_week=MON_FRI, now=NOW) == (end, label)


def test_ahead_window_floor_when_the_following_period_is_over():
    sunday = datetime(2026, 12, 13, 12, 0, tzinfo=TORONTO)
    assert ahead_window("last-week", start=None, end=None, tz=TORONTO, work_week=MON_FRI, now=sunday) == (
        local(2026, 12, 15), "Mon Dec 14")


def test_ahead_window_for_dates():
    w = lambda s, e: ahead_window(None, start=s, end=e, tz=TORONTO, work_week=MON_FRI, now=NOW)
    assert w(date(2026, 12, 1), date(2026, 12, 7)) == (local(2026, 12, 15), "Dec 10 \u2013 Dec 14")  # label from today
    assert w(date(2026, 11, 1), date(2026, 11, 30)) == (local(2026, 12, 31), "Dec 10 \u2013 Dec 30")
    assert w(date(2026, 12, 10), date(2026, 12, 16)) == (local(2026, 12, 24), "Dec 17 \u2013 Dec 23")  # ahead of today
    assert w(date(2026, 1, 1), date(2026, 3, 31)) == (local(2026, 12, 12), "Fri Dec 11")  # capped, then floor


def test_ahead_window_one_day_range_names_the_day():
    w = lambda s, e: ahead_window(None, start=s, end=e, tz=TORONTO, work_week=MON_FRI, now=NOW)
    assert w(date(2026, 12, 16), date(2026, 12, 16)) == (local(2026, 12, 18), "Thu Dec 17")  # not "Dec 17 \u2013 Dec 17"
    assert w(date(2026, 12, 20), date(2026, 12, 20)) == (local(2026, 12, 22), "Mon Dec 21")  # a weekend range, a Monday window


@pytest.mark.parametrize("word, start, end", [
    ("fortnight", None, None),
    (None, date(2026, 12, 7), None),
    ("today", date(2026, 12, 7), date(2026, 12, 8)),
])
def test_ahead_window_bad_arguments_are_usage_errors(word, start, end):
    with pytest.raises(UsageError):
        ahead_window(word, start=start, end=end, tz=TORONTO, work_week=MON_FRI, now=NOW)


def test_ahead_window_yesterday_on_a_friday_has_no_floor():
    friday = datetime(2026, 12, 11, 9, 0, tzinfo=TORONTO)
    assert ahead_window("yesterday", start=None, end=None, tz=TORONTO, work_week=MON_FRI, now=friday) == (
        local(2026, 12, 12), "today")


def test_ahead_window_sunday_work_week():
    sun_thu = ["sun", "mon", "tue", "wed", "thu"]
    assert ahead_window("this-week", start=None, end=None, tz=TORONTO, work_week=sun_thu, now=NOW) == (
        local(2026, 12, 18), "the week of Dec 13")


def test_ahead_window_override():
    assert ahead_window("last-month", start=None, end=None, tz=TORONTO, work_week=MON_FRI, now=NOW,
                        upcoming_days=5) == (local(2026, 12, 18), "the workdays through Thu Dec 17")


def test_ahead_window_override_of_zero_days_is_today():
    assert ahead_window("last-month", start=None, end=None, tz=TORONTO, work_week=MON_FRI, now=NOW,
                        upcoming_days=0) == (local(2026, 12, 11), "today")
