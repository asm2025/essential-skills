import locale
from datetime import date

import pytest

from ws import targets
from ws.cli import RuntimeFailure, UsageError
from ws.items import Item

CFG = {"me": {"name": "Alex"}}

WEEKLY_NOTES = {
    "sheet": "Weekly Notes", "header_row": 1, "row_per": "report", "section": None,
    "columns": {
        "Week Of": "Wk of {week_monday:%b %-d}",
        "Person": "{me.name}",
        "Wins / Highlights": "{highlights}",
        "Why Anything Is Off Track": "{risks}",
        "Blockers / Help Needed": "{blockers}\n{requests}",
    },
}

ITEMS = {i.id: i for i in [
    Item(id="a", kind="commit", start="2026-12-09T10:00:00+00:00", end=None, client="woodgrove", source="git",
         title="t"),
    Item(id="b", kind="email_sent", start="2026-12-08T10:00:00+00:00", end=None, client="woodgrove",
         source="graph", title="t", sources=["graph", "outlook-desktop"]),
]}


def entry(text, items=(), link=None, tag=None):
    return {"text": text, "items": list(items), "link": link, "tag": tag}


def client(name, sections=None, level="full", hours_total=None):
    return {"client": name, "level": level, "hours_total": hours_total, "sections": sections or {}}


def report(clients, type="report", start="2026-12-09", end="2026-12-11"):
    return {"version": 1, "type": type, "period": {"start": start, "end": end, "label": "W"}, "clients": clients}


def woodgrove_report():
    return report([client("woodgrove", {
        "highlights": [entry("win", ["a"])],
        "blockers_and_risks": [entry("risk x", tag="risk"), entry("blocker y", tag="blocker")],
        "requests": [entry("request z")],
        "action_items": [entry("Ship it", ["a", "b"], link="https://x/1"), entry("Test it", ["b"])],
    }, hours_total=3.5)])


def test_weekly_notes_row():
    headers, rows = targets.target_rows(WEEKLY_NOTES, woodgrove_report(), CFG, ITEMS)
    assert headers == list(WEEKLY_NOTES["columns"])
    assert rows == [["Wk of Dec 7", "Alex", "- win", "- risk x", "- blocker y\n- request z"]]


def test_empty_sections_do_not_leave_stray_newlines():
    rep = report([client("woodgrove", {"requests": [entry("only request")]})])
    _, rows = targets.target_rows(WEEKLY_NOTES, rep, CFG, ITEMS)
    assert rows[0][4] == "- only request" and rows[0][2] == ""


def test_percent_dash_portable():
    assert targets.format_template("{week_monday:%-m/%-d}", {"week_monday": date(2026, 12, 7)}) == "12/7"
    assert targets.format_template("{d:%-d.%-m.%Y|%%}", {"d": date(2026, 1, 5)}) == "5.1.2026|%"


def test_english_month_any_locale():
    previous = locale.setlocale(locale.LC_TIME)
    chosen = None
    for name in ("de_DE.UTF-8", "de_DE", "German_Germany.1252"):
        try:
            locale.setlocale(locale.LC_TIME, name)
        except locale.Error:
            continue
        chosen = name
        break
    if chosen is None:
        pytest.skip("no non-English locale is installed")
    try:
        fields = {"week_monday": date(2026, 12, 7)}
        assert targets.format_template("{week_monday:%b %-d}", fields) == "Dec 7"
        assert targets.format_template("{week_monday:%A %B %a}", fields) == "Monday December Mon"
    finally:
        locale.setlocale(locale.LC_TIME, previous)


def test_english_names_from_fixed_tables():
    fields = {"d": date(2026, 3, 4)}
    assert targets.format_template("{d:%a %A %b %B}", fields) == "Wed Wednesday Mar March"


def test_template_fields_literals_and_braces():
    fields = {"name": "x", "me.name": "Alex", "hours_total": 3.5, "client": "Woodgrove"}
    assert targets.format_template("{me.name}: {name} {{ok}} {hours_total:.2f}", fields) == "Alex: x {ok} 3.50"


def test_unknown_field_error():
    with pytest.raises(UsageError, match="bogus"):
        targets.format_template("{bogus}", {"client": "x"})
    bad = {**WEEKLY_NOTES, "columns": {"X": "{nope}"}}
    with pytest.raises(UsageError, match="nope"):
        targets.target_rows(bad, report([]), CFG, ITEMS)
    risks_in_standup = {**WEEKLY_NOTES, "columns": {"X": "{risks}"}}
    with pytest.raises(UsageError, match="risks"):
        targets.target_rows(risks_in_standup, report([client("woodgrove")], type="standup"), CFG, ITEMS)


def test_bad_format_spec_is_a_usage_error():
    with pytest.raises(UsageError):
        targets.format_template("{n:%Q}", {"n": date(2026, 1, 1)})
    with pytest.raises(UsageError):
        targets.format_template("{n:.2f}", {"n": "text"})


def test_row_per_report_merges_several_clients():
    rep = report([client("woodgrove", {"highlights": [entry("V win")]}, hours_total=2),
                  client("fabrikam", {"highlights": [entry("F win")]}, hours_total=1.5)])
    target = {"row_per": "report", "columns": {"Clients": "{client}", "Wins": "{highlights}", "Hours": "{hours_total}",
                                                "Period": "{period_start:%Y-%m-%d}..{period_end:%-d}"}}
    _, rows = targets.target_rows(target, rep, CFG, ITEMS)
    assert rows == [["Woodgrove, Fabrikam", "- [Woodgrove] V win\n- [Fabrikam] F win", 3.5, "2026-12-09..11"]]


def test_row_per_client():
    rep = report([client("woodgrove", {"highlights": [entry("V win")]}, hours_total=2),
                  client("fabrikam", {"highlights": [entry("F win")]}, hours_total=1.5)])
    target = {"row_per": "client", "columns": {"Client": "{client}", "Wins": "{highlights}", "Hours": "{hours_total}"}}
    headers, rows = targets.target_rows(target, rep, CFG, ITEMS)
    assert headers == ["Client", "Wins", "Hours"]
    assert rows == [["Woodgrove", "- V win", 2], ["Fabrikam", "- F win", 1.5]]


def test_row_per_item_todos():
    target = {"row_per": "item", "section": "action_items",
              "columns": {"Task": "{text}", "Link": "{link}", "Client": "{client}", "Date": "{date}",
                          "Source": "{source}", "Tag": "{tag}", "Who": "{me.name}"}}
    headers, rows = targets.target_rows(target, woodgrove_report(), CFG, ITEMS)
    assert headers == list(target["columns"])
    assert rows == [["Ship it", "https://x/1", "Woodgrove", "2026-12-08", "git, graph, outlook-desktop", "", "Alex"],
                    ["Test it", "", "Woodgrove", "2026-12-08", "graph, outlook-desktop", "", "Alex"]]


def test_row_per_item_blockers_by_tag_and_unknown_section():
    target = {"row_per": "item", "section": "risks", "columns": {"T": "{text}", "Tag": "{tag}"}}
    _, rows = targets.target_rows(target, woodgrove_report(), CFG, ITEMS)
    assert rows == [["risk x", "risk"]]
    bad = {"row_per": "item", "section": "bogus", "columns": {"T": "{text}"}}
    with pytest.raises(UsageError, match="bogus"):
        targets.target_rows(bad, woodgrove_report(), CFG, ITEMS)


def test_next_steps_field_names_the_replacement():
    target = {"row_per": "report", "section": None, "columns": {"Next": "{next_steps}"}}
    with pytest.raises(UsageError, match="next_steps was replaced by action_items and focus"):
        targets.target_rows(target, woodgrove_report(), CFG, ITEMS)


def test_next_steps_section_names_the_replacement():
    target = {"row_per": "item", "section": "next_steps", "columns": {"T": "{text}"}}
    with pytest.raises(UsageError, match="next_steps was replaced by action_items and focus"):
        targets.target_rows(target, woodgrove_report(), CFG, ITEMS)


def test_focus_and_action_items_fields():
    rep = report([client("woodgrove", {"action_items": [entry("Ship it")], "focus": [entry("Land the release")]}),
                  client("fabrikam", {"action_items": [entry("Call them")], "focus": [entry("Plan Q1")]})])
    target = {"row_per": "client", "section": None,
              "columns": {"C": "{client}", "A": "{action_items}", "F": "{focus}"}}
    _, rows = targets.target_rows(target, rep, CFG, ITEMS)
    assert rows == [["Woodgrove", "- Ship it", "- Land the release"], ["Fabrikam", "- Call them", "- Plan Q1"]]


def test_row_per_item_skips_a_client_whose_level_excludes_the_section():
    rep = report([client("woodgrove", {"action_items": [entry("Ship it")]}),
                  client("fabrikam", {"highlights": [entry("F")]}, level="summary")])
    rep["clients"][1]["sections"]["action_items"] = [entry("Should not show")]
    target = {"row_per": "item", "section": "action_items", "columns": {"T": "{text}", "C": "{client}"}}
    _, rows = targets.target_rows(target, rep, CFG, ITEMS)
    assert rows == [["Ship it", "Woodgrove"]]


TS_ROWS = [
    {"date": "2026-12-07", "client": "woodgrove", "project": "Portal", "task": "Login", "final_hours": 2.5,
     "proposed_hours": 2, "basis": "meeting 45m"},
    {"date": "2026-12-08", "client": "woodgrove", "project": "Portal", "task": "Fix", "final_hours": 1.0,
     "proposed_hours": 1, "basis": "commits"},
    {"date": "2026-12-08", "client": "fabrikam", "project": "", "task": "Total", "final_hours": 3.0,
     "proposed_hours": 3, "basis": ""},
]


def ts_report():
    return report([client("woodgrove"), client("fabrikam", level="summary")], type="timesheet",
                  start="2026-12-07", end="2026-12-11")


def test_timesheet_item_rows():
    target = {"row_per": "item", "section": None,
              "columns": {"Date": "{date}", "Client": "{client}", "Project": "{project}", "Task": "{task}",
                          "Hours": "{hours}", "Basis": "{basis}", "Week": "{week_monday:%-m/%-d}"}}
    _, rows = targets.target_rows(target, ts_report(), CFG, ITEMS, timesheet_rows=TS_ROWS)
    assert rows[0] == ["2026-12-07", "Woodgrove", "Portal", "Login", 2.5, "meeting 45m", "12/7"]
    assert len(rows) == 3 and rows[2][3] == "Total" and rows[2][4] == 3.0


def test_timesheet_report_and_client_rows_are_totals():
    target = {"row_per": "report", "columns": {"Clients": "{client}", "Hours": "{hours_total}"}}
    _, rows = targets.target_rows(target, ts_report(), CFG, ITEMS, timesheet_rows=TS_ROWS)
    assert rows == [["Woodgrove, Fabrikam", 6.5]]
    per_client = {"row_per": "client", "columns": {"Client": "{client}", "Hours": "{hours_total}"}}
    _, rows = targets.target_rows(per_client, ts_report(), CFG, ITEMS, timesheet_rows=TS_ROWS)
    assert rows == [["Woodgrove", 3.5], ["Fabrikam", 3.0]]


def test_timesheet_target_needs_rows():
    target = {"row_per": "report", "columns": {"Hours": "{hours_total}"}}
    with pytest.raises(RuntimeFailure, match="timesheet"):
        targets.target_rows(target, ts_report(), CFG, ITEMS)


def test_row_per_item_date_follows_the_client_zone():
    from zoneinfo import ZoneInfo
    late = {"late": Item(id="late", kind="commit", start="2026-12-08T23:30:00+00:00", end=None, client="woodgrove",
                         source="git", title="t")}
    rep = report([client("woodgrove", {"action_items": [entry("Ship it", ["late"])]})])
    target = {"row_per": "item", "section": "action_items", "columns": {"D": "{date}"}}
    assert targets.target_rows(target, rep, CFG, late)[1] == [["2026-12-08"]]
    zones = {"woodgrove": ZoneInfo("Africa/Cairo")}
    assert targets.target_rows(target, rep, CFG, late, zones=zones)[1] == [["2026-12-09"]]
