from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from ws.config import HOURS_DEFAULTS
from ws.hours import Row, estimate, spread_total, task_key_for
from ws.items import Item

UTC = ZoneInfo("UTC")
TZ = {"acme": UTC}
DAY = "2026-12-07"


def at(hhmm, day=DAY):
    return f"{day}T{hhmm}:00+00:00"


def mk(id, kind, start, end=None, **kw):
    kw.setdefault("source", "git")
    kw.setdefault("title", id)
    kw.setdefault("client", "acme")
    return Item(id=id, kind=kind, start=start, end=end, **kw)


def commit(id, hhmm, project="portal", **kw):
    return mk(id, "commit", at(hhmm), project=project, **kw)


def meeting(id, start, end, title=None, **kw):
    return mk(id, "meeting", at(start), at(end), title=title or id, source="graph", **kw)


def email(id, hhmm, **kw):
    return mk(id, "email_sent", at(hhmm), source="graph", **kw)


def run(items, settings=None, tz=None, **kw):
    return estimate(items, dict(HOURS_DEFAULTS, **(settings or {})), tz or TZ, **kw)


def by_key(rows):
    return {r.task_key: r for r in rows}


TORONTO = ZoneInfo("America/Toronto")
PERIOD = {"acme": (datetime(2026, 12, 7, tzinfo=TORONTO), datetime(2026, 12, 12, tzinfo=TORONTO))}


def test_commit_after_midnight_gives_one_row_in_the_period():
    item = mk("c1", "commit", "2026-12-07T00:10:00-05:00", project="portal")
    rows = run([item], tz={"acme": TORONTO}, period_by_client=PERIOD)
    assert [(r.date, r.proposed_hours) for r in rows] == [("2026-12-07", 0.25)]


def test_meeting_across_the_period_end_is_clipped():
    item = mk("m1", "meeting", "2026-12-11T23:30:00-05:00", "2026-12-12T00:30:00-05:00", source="graph")
    rows = run([item], tz={"acme": TORONTO}, period_by_client=PERIOD)
    assert [(r.date, r.proposed_hours) for r in rows] == [("2026-12-11", 0.5)]


def test_meeting_across_the_period_start_is_clipped():
    item = mk("m1", "meeting", "2026-12-06T23:30:00-05:00", "2026-12-07T00:30:00-05:00", source="graph")
    rows = run([item], tz={"acme": TORONTO}, period_by_client=PERIOD)
    assert [(r.date, r.proposed_hours) for r in rows] == [("2026-12-07", 0.5)]


@pytest.mark.parametrize("commit_at, first_day, last_day", [
    ("2026-03-08T00:10:00-05:00", datetime(2026, 3, 8, tzinfo=TORONTO), datetime(2026, 3, 13, tzinfo=TORONTO)),
    ("2026-11-01T00:10:00-04:00", datetime(2026, 11, 1, tzinfo=TORONTO), datetime(2026, 11, 6, tzinfo=TORONTO)),
])
def test_commit_after_midnight_on_a_dst_change_day_gives_one_row_that_day(commit_at, first_day, last_day):
    item = mk("c1", "commit", commit_at, project="portal")
    rows = run([item], tz={"acme": TORONTO}, period_by_client={"acme": (first_day, last_day)})
    assert [(r.date, r.proposed_hours) for r in rows] == [(commit_at[:10], 0.25)]


def test_a_commit_session_starting_before_the_period_is_clipped_to_its_start():
    # Unclipped the session is 09:30 to 10:00 (0.5h); the period starts at 09:45.
    item = mk("c1", "commit", "2026-12-07T10:00:00-05:00", project="portal")
    period = {"acme": (datetime(2026, 12, 7, 9, 45, tzinfo=TORONTO), datetime(2026, 12, 12, tzinfo=TORONTO))}
    assert [r.proposed_hours for r in run([item], tz={"acme": TORONTO})] == [0.5]
    rows = run([item], tz={"acme": TORONTO}, period_by_client=period)
    assert [(r.date, r.proposed_hours) for r in rows] == [("2026-12-07", 0.25)]


def test_items_wholly_outside_the_period_give_no_row():
    items = [
        mk("c1", "commit", "2026-12-06T10:00:00-05:00", project="portal"),
        mk("c2", "commit", "2026-12-12T10:00:00-05:00", project="portal"),
        mk("m1", "meeting", "2026-12-06T10:00:00-05:00", "2026-12-06T11:00:00-05:00", source="graph"),
    ]
    assert run(items, tz={"acme": TORONTO}, period_by_client=PERIOD) == []


def test_lead_in_stays_on_the_first_commits_day_without_a_period():
    rows = run([mk("c1", "commit", "2026-12-07T00:10:00+00:00", project="portal")])
    assert [r.date for r in rows] == ["2026-12-07"]


# --------------------------------------------------------------------------- task keys

def test_task_key_for():
    assert task_key_for(commit("c1", "10:00", refs=["PMNV-33", "X-1"])) == "PMNV-33"
    assert task_key_for(commit("c2", "10:00")) == "repo:portal"
    assert task_key_for(mk("p", "pull_request", at("10:00"), project="api")) == "repo:api"
    assert task_key_for(mk("r", "review", at("10:00"), project="api")) == "repo:api"
    assert task_key_for(meeting("m", "10:00", "11:00", title="Weekly  SYNC!")) == "meeting:weekly sync"
    assert task_key_for(mk("t", "transcript", at("10:00"), title="Weekly sync")) == "meeting:weekly sync"
    assert task_key_for(mk("ch", "chat", at("10:00"), thread="t-9")) == "chat:t-9"
    assert task_key_for(mk("ch2", "chat", at("10:00"))) == "chat:ch2"
    assert task_key_for(email("e", "10:00")) == "email:acme"
    assert task_key_for(mk("e2", "email_received", at("10:00"))) == "email:acme"


# --------------------------------------------------------------------------- commits

def test_commit_session():
    rows = run([commit("c1", "10:05"), commit("c2", "11:00"), commit("c3", "12:40")])
    assert len(rows) == 1
    row = rows[0]
    assert row.proposed_hours == 3.0
    assert row.basis == "commits 10:05\u201312:40, estimated"
    assert row.date == DAY and row.client == "acme" and row.project == "portal"
    assert row.task == "portal" and row.task_key == "repo:portal"
    assert row.items == ["c1", "c2", "c3"]
    assert row.final_hours is None and row.new is False and row.long_day is False


def test_session_gap():
    rows = run([commit("c1", "09:00"), commit("c2", "11:30")])
    assert len(rows) == 1
    assert rows[0].proposed_hours == 1.0


def test_meeting_inside_session_not_double():
    items = [commit("c1", "10:00"), commit("c1b", "11:00"), commit("c2", "12:00"), meeting("m1", "10:00", "11:00", title="Design review")]
    rows = by_key(run(items))
    assert sum(r.proposed_hours for r in rows.values()) == 2.5
    assert rows["meeting:design review"].proposed_hours == 1.0
    assert rows["meeting:design review"].basis == "meeting 60m"
    assert rows["repo:portal"].proposed_hours == 1.5


def test_meeting_basis_when_part_taken():
    # A worklog on another task covers 10:15-10:30 of the 45-minute meeting.
    items = [
        meeting("m1", "10:00", "10:45", title="Sync"),
        mk("w1", "jira_worklog", at("10:15"), at("10:30"), refs=["PMNV-1"], source="jira"),
    ]
    rows = by_key(run(items))
    assert rows["meeting:sync"].basis == "meeting 45m (30m counted)"
    assert rows["PMNV-1"].basis == "Jira worklog 15m"


def test_meeting_without_end_adds_nothing_and_transcript_with_end_counts():
    items = [
        mk("m1", "meeting", at("10:00"), None, title="No end"),
        mk("t1", "transcript", at("14:00"), at("15:00"), title="Notetaker call", source="transcripts"),
    ]
    rows = run(items)
    assert [(r.task_key, r.proposed_hours) for r in rows] == [("meeting:notetaker call", 1.0)]


def test_emails_absorbed():
    items = [
        commit("c1", "10:00"), commit("c1b", "11:00"), commit("c2", "12:00"),
        email("e0", "10:30"),
        email("e1", "15:00"), email("e2", "16:00"), email("e3", "17:00"),
    ]
    rows = by_key(run(items))
    assert set(rows) == {"repo:portal", "email:acme"}
    assert rows["repo:portal"].proposed_hours == 2.5
    assert rows["email:acme"].proposed_hours == 0.25
    assert rows["email:acme"].basis == "emails 3\u00d75m"
    assert rows["email:acme"].task == "Email" and rows["email:acme"].project is None
    assert rows["email:acme"].items == ["e0", "e1", "e2", "e3"]


def test_lone_email_dropped():
    assert run([email("e1", "10:00")]) == []


def test_rows_sum_to_day_total():
    items = [
        meeting("m1", "09:00", "09:20", title="A"),
        meeting("m2", "11:00", "11:20", title="B"),
        meeting("m3", "14:00", "14:20", title="C"),
    ]
    rows = run(items)
    assert sum(r.proposed_hours for r in rows) == 1.0
    assert sorted(r.proposed_hours for r in rows) == [0.25, 0.25, 0.5]


def test_pr_only_no_row():
    items = [
        mk("p1", "pull_request", at("10:00"), project="portal"),
        mk("r1", "review", at("11:00"), project="portal"),
    ]
    assert run(items) == []


def test_upcoming_ignored():
    items = [meeting("m1", "10:00", "11:00", flags=["upcoming"])]
    assert run(items) == []


def test_items_after_now_ignored():
    items = [meeting("m1", "10:00", "11:00", title="Held"), meeting("m2", "14:00", "15:00", title="Not yet")]
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    rows = run(items, now=now)
    assert [r.task_key for r in rows] == ["meeting:held"]
    assert len(run(items)) == 2


def test_a_meeting_in_progress_counts_only_up_to_now():
    items = [meeting("m1", "10:00", "12:00", title="Long call")]
    now = datetime(2026, 12, 7, 11, 0, tzinfo=timezone.utc)
    (row,) = run(items, now=now)
    assert row.proposed_hours == 1.0 and row.items == ["m1"]
    assert run(items, now=datetime(2026, 12, 7, 10, 30, tzinfo=timezone.utc))[0].proposed_hours == 0.5
    assert run(items)[0].proposed_hours == 2.0  # no clock: the meeting's own end
    # a meeting that has ended is not shortened, and an item's own end is never moved
    assert run(items, now=datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc))[0].proposed_hours == 2.0


def test_a_transcript_in_progress_is_clamped_too():
    items = [mk("t1", "transcript", at("10:00"), at("12:00"), title="Call", source="graph")]
    (row,) = run(items, now=datetime(2026, 12, 7, 10, 30, tzinfo=timezone.utc))
    assert row.proposed_hours == 0.5


def test_now_at_exactly_midnight_cuts_a_meeting_across_it():
    items = [mk("m1", "meeting", at("23:00"), at("01:00", day="2026-12-08"), title="Late call", source="graph")]
    midnight = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)
    rows = run(items, now=midnight)
    assert [(r.date, r.proposed_hours) for r in rows] == [("2026-12-07", 1.0)]  # nothing for the day that has not begun


def test_a_meeting_starting_exactly_now_counts_nothing_and_does_not_fail():
    items = [mk("m1", "meeting", at("00:00", day="2026-12-08"), at("01:00", day="2026-12-08"), source="graph")]
    assert run(items, now=datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)) == []


def test_worklog_overrides():
    items = [
        commit("c1", "10:00", refs=["PMNV-33"], title="PMNV-33 fix login"),
        commit("c2", "12:00", refs=["PMNV-33"]),
        mk("w1", "jira_worklog", at("13:00"), at("15:00"), refs=["PMNV-33"], source="jira", title="PMNV-33 Fix login"),
    ]
    rows = run(items)
    assert len(rows) == 1
    assert rows[0].proposed_hours == 2.0
    assert rows[0].basis == "Jira worklog 2h"
    assert rows[0].task_key == "PMNV-33"
    assert rows[0].task == "PMNV-33 Fix login"
    assert rows[0].items == ["c1", "c2", "w1"]


def test_jira_task_text_adds_key():
    items = [mk("w1", "jira_worklog", at("13:00"), at("14:00"), refs=["PMNV-5"], source="jira", title="Fix login")]
    assert run(items)[0].task == "PMNV-5: Fix login"


def test_cross_zone_date():
    toronto = {"acme": ZoneInfo("America/Toronto")}
    item = mk("c1", "commit", "2026-12-08T01:30:00+02:00", project="portal")
    rows = run([item], tz=toronto)
    assert [r.date for r in rows] == ["2026-12-07"]


def test_interval_split_at_local_midnight():
    toronto = {"acme": ZoneInfo("America/Toronto")}
    # 23:00 to 01:00 Toronto time (UTC-5): one hour on each local day.
    item = mk("m1", "meeting", "2026-12-08T04:00:00+00:00", "2026-12-08T06:00:00+00:00", title="Late call")
    rows = run([item], tz=toronto)
    assert [(r.date, r.proposed_hours) for r in rows] == [("2026-12-07", 1.0), ("2026-12-08", 1.0)]


def test_duration_math_in_utc_across_dst():
    # Toronto leaves daylight time on 2026-11-01: 00:30 EDT to 03:30 EST is four real hours.
    toronto = {"acme": ZoneInfo("America/Toronto")}
    item = mk("m1", "meeting", "2026-11-01T00:30:00-04:00", "2026-11-01T03:30:00-05:00", title="Overnight")
    rows = run([item], tz=toronto)
    assert sum(r.proposed_hours for r in rows) == 4.0


def test_long_day():
    rows = run([meeting("m1", "08:00", "18:30", title="Workshop")])
    assert rows[0].proposed_hours == 10.5
    assert rows[0].long_day is True
    assert run([meeting("m2", "08:00", "18:00", title="Workshop")])[0].long_day is False


def test_long_day_with_several_rows_flags_every_row():
    items = [
        meeting("m1", "08:00", "11:00", title="Workshop"),
        meeting("m2", "12:00", "16:00", title="Review"),
        meeting("m3", "16:00", "19:30", title="Planning"),
        mk("m4", "meeting", at("08:00", "2026-12-08"), at("09:00", "2026-12-08"), title="Short day", source="graph"),
    ]
    rows = run(items)
    long_rows = [r for r in rows if r.date == DAY]
    assert len(long_rows) == 3
    assert sum(r.proposed_hours for r in long_rows) == 10.5
    assert all(r.long_day for r in long_rows)
    assert [r.long_day for r in rows if r.date == "2026-12-08"] == [False]


def test_rows_sorted_by_task_ignoring_case():
    items = [
        meeting("m1", "09:00", "10:00", title="Zebra"),
        meeting("m2", "11:00", "12:00", title="apple"),
        meeting("m3", "13:00", "14:00", title="Mango"),
    ]
    assert [r.task for r in run(items)] == ["apple", "Mango", "Zebra"]


def test_no_empty_days():
    assert run([]) == []
    assert run([mk("ch", "chat", at("10:00"), thread="t")]) == []


def test_rounding_half_up():
    item = mk("m1", "meeting", "2026-12-07T10:00:00+00:00", "2026-12-07T11:07:30+00:00", title="Odd")
    assert run([item])[0].proposed_hours == 1.25


def test_clients_and_days_are_separate():
    tz = {"acme": UTC, "beta": UTC}
    items = [
        meeting("m1", "10:00", "11:00", title="Sync"),
        meeting("m2", "10:00", "11:00", title="Sync", client="beta"),
        mk("m3", "meeting", at("10:00", "2026-12-08"), at("12:00", "2026-12-08"), title="Sync"),
    ]
    rows = run(items, tz=tz)
    assert [(r.date, r.client, r.proposed_hours) for r in rows] == [
        (DAY, "acme", 1.0), (DAY, "beta", 1.0), ("2026-12-08", "acme", 2.0),
    ]


def test_priority_tie_goes_to_earlier_start():
    items = [
        meeting("m1", "10:00", "11:00", title="Early"),
        meeting("m2", "10:30", "11:30", title="Late"),
    ]
    rows = by_key(run(items))
    assert rows["meeting:early"].proposed_hours == 1.0
    assert rows["meeting:late"].proposed_hours == 0.5
    assert rows["meeting:late"].basis == "meeting 60m (30m counted)"


def test_equal_priority_and_start_is_decided_by_task_key():
    first = [meeting("m1", "10:00", "11:00", title="Bravo"), meeting("m2", "10:00", "10:30", title="Alpha")]
    for items in (first, list(reversed(first))):
        rows = by_key(run(items))
        assert rows["meeting:alpha"].proposed_hours == 0.5
        assert rows["meeting:bravo"].proposed_hours == 0.5
        assert rows["meeting:bravo"].basis == "meeting 60m (30m counted)"


def test_unknown_client_zone_is_an_error():
    from ws.cli import RuntimeFailure

    with pytest.raises(RuntimeFailure):
        run([meeting("m1", "10:00", "11:00", client="ghost")])


# --------------------------------------------------------------------------- spread_total

def row(hours, key="k"):
    return Row(date=DAY, client="acme", project=None, task=key, task_key=key, proposed_hours=hours, basis="")


def test_spread_total():
    rows = [row(1.0, "a"), row(2.0, "b"), row(1.0, "c")]
    spread_total(rows, 6, 0.25)
    assert [r.final_hours for r in rows] == [1.5, 3.0, 1.5]


def test_spread_total_remainder():
    rows = [row(1, "a"), row(1, "b"), row(1, "c")]
    spread_total(rows, 1, 0.25)
    assert sum(r.final_hours for r in rows) == 1.0
    assert all(r.final_hours >= 0 for r in rows)


def test_spread_total_never_negative():
    rows = [row(1, str(i)) for i in range(7)]
    spread_total(rows, 1, 0.25)
    assert sum(r.final_hours for r in rows) == 1.0
    assert all(r.final_hours >= 0 for r in rows)


def test_spread_total_all_zero_is_equal():
    rows = [row(0, "a"), row(0, "b")]
    spread_total(rows, 2, 0.25)
    assert [r.final_hours for r in rows] == [1.0, 1.0]
