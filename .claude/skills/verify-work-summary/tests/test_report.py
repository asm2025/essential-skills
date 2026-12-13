import copy

import pytest

from ws.cli import RuntimeFailure
from ws.report import (
    LEVEL_SECTIONS, SECTIONS, display_name, field_values, load_report, timesheet_rows_for, uncited_entries,
    validate_report,
)

ALLOWED = {"git:woodgrove:portal:3f2a9c1", "mail:abc", "cal:1"}


def selection(levels=None, mode="client"):
    return {"mode": mode, "name": "woodgrove", "levels": levels or {"woodgrove": "full"}, "counts": {},
            "unassigned": 0, "dropped_other_clients": 0, "duplicate_ids": []}


def entry(text="Shipped it", items=("git:woodgrove:portal:3f2a9c1",), tag=None, link=None):
    return {"text": text, "items": list(items), "tag": tag, "link": link}


def report(clients=None, type="report", unassigned=None):
    data = {
        "version": 1, "type": type, "language": "English",
        "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "Week of Dec 7, 2026"},
        "clients": clients if clients is not None else [
            {"client": "woodgrove", "level": "full", "hours_total": 31.5, "sections": {"highlights": [entry()]}}
        ],
    }
    if unassigned is not None:
        data["unassigned"] = unassigned
    return data


def test_valid_report():
    assert validate_report(report(), selection(), ALLOWED) == []


def test_valid_report_every_section_and_tags():
    sections = {
        "highlights": [entry()], "progress": [entry("p")], "meetings": [entry("m", ["cal:1"])],
        "blockers_and_risks": [entry("b", ["mail:abc"], tag="blocker"), entry("r", ["mail:abc"], tag="risk")],
        "requests": [entry("q", ["mail:abc"], link="https://x.example/1")], "action_items": [entry("n")],
    }
    clients = [{"client": "woodgrove", "level": "full", "hours_total": None, "sections": sections}]
    assert validate_report(report(clients), selection(), ALLOWED) == []


def test_section_beyond_level():
    clients = [{"client": "woodgrove", "level": "summary", "hours_total": 1,
                "sections": {"highlights": [entry()], "meetings": [entry("m", ["cal:1"])]}}]
    errors = validate_report(report(clients), selection({"woodgrove": "summary"}), ALLOWED)
    assert len(errors) == 1
    assert "meetings" in errors[0] and "summary" in errors[0]


def test_hours_level_keeps_no_section():
    clients = [{"client": "woodgrove", "level": "hours", "hours_total": 8, "sections": {"highlights": [entry()]}}]
    errors = validate_report(report(clients), selection({"woodgrove": "hours"}), ALLOWED)
    assert len(errors) == 1 and "highlights" in errors[0]
    clients[0]["sections"] = {}
    assert validate_report(report(clients), selection({"woodgrove": "hours"}), ALLOWED) == []


def test_unknown_section_for_type():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {"done": [entry()]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "done" in errors[0] and "unknown" in errors[0]


def test_standup_levels():
    assert LEVEL_SECTIONS["standup"]["full"] == ("done", "today", "blockers")
    assert LEVEL_SECTIONS["standup"]["summary"] == ("done",)
    assert LEVEL_SECTIONS["standup"]["hours"] == ()
    clients = [{"client": "woodgrove", "level": "summary", "hours_total": None,
                "sections": {"done": [entry()], "today": [entry("t")]}}]
    errors = validate_report(report(clients, type="standup"), selection({"woodgrove": "summary"}), ALLOWED)
    assert len(errors) == 1 and "today" in errors[0]


def test_timesheet_has_no_sections():
    assert SECTIONS["timesheet"] == ()
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 8, "sections": {}}]
    assert validate_report(report(clients, type="timesheet"), selection(), ALLOWED) == []
    clients[0]["sections"] = {"highlights": [entry()]}
    assert validate_report(report(clients, type="timesheet"), selection(), ALLOWED)


def test_foreign_item_id():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1,
                "sections": {"highlights": [entry(items=["git:woodgrove:portal:3f2a9c1", "jira:HOURS-ONLY-1"])]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "jira:HOURS-ONLY-1" in errors[0]


def test_client_not_selected():
    clients = [{"client": "fabrikam", "level": "full", "hours_total": 1, "sections": {"highlights": [entry()]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "fabrikam" in errors[0]


def test_level_differs_from_selection():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {"meetings": [entry("m", ["cal:1"])]}}]
    errors = validate_report(report(clients), selection({"woodgrove": "summary"}), ALLOWED)
    assert any("level" in e and "summary" in e for e in errors)
    # the selection's level still limits the sections, so the lie does not open them
    assert any("meetings" in e for e in errors)


def test_tag_misplaced():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1,
                "sections": {"highlights": [entry(tag="risk")]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "tag" in errors[0]


def test_tag_required_and_limited_in_blockers_and_risks():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1,
                "sections": {"blockers_and_risks": [entry(tag=None), entry(tag="doom")]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 2


def test_unassigned_only_combined():
    data = report(unassigned=[{"text": "Orphan", "items": ["mail:abc"]}])
    errors = validate_report(data, selection(), ALLOWED)
    assert len(errors) == 1 and "unassigned" in errors[0]
    assert validate_report(data, selection(mode="combined"), ALLOWED) == []
    assert validate_report(report(unassigned=[]), selection(), ALLOWED) == []


def test_unassigned_items_must_be_allowed():
    data = report(unassigned=[{"text": "Orphan", "items": ["nope"]}])
    errors = validate_report(data, selection(mode="combined"), ALLOWED)
    assert len(errors) == 1 and "nope" in errors[0]


def test_every_error_is_listed():
    clients = [
        {"client": "fabrikam", "level": "full", "hours_total": 1, "sections": {"highlights": [entry(items=["x"])]}},
        {"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {"bogus": [entry()]}},
    ]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 3


def test_malformed_shapes_are_errors_not_crashes():
    assert validate_report([], selection(), ALLOWED)
    assert validate_report({"version": 2, "type": "memo", "clients": "x", "period": 3}, selection(), ALLOWED)
    data = report([{"client": "woodgrove", "level": "full", "sections": {"highlights": ["plain"]}}])
    assert validate_report(data, selection(), ALLOWED)
    data = report([{"client": "woodgrove", "level": "full", "sections": {"highlights": [{"text": "", "items": "git"}]}}])
    assert validate_report(data, selection(), ALLOWED)
    data = report()
    data["clients"].append(copy.deepcopy(data["clients"][0]))
    assert any("twice" in e for e in validate_report(data, selection(), ALLOWED))


def test_load_report(tmp_path):
    path = tmp_path / "r.json"
    path.write_text('{"version": 1}', encoding="utf-8")
    assert load_report(path) == {"version": 1}
    with pytest.raises(RuntimeFailure, match="nope.json"):
        load_report(tmp_path / "nope.json")
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(RuntimeFailure, match="r.json"):
        load_report(path)
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(RuntimeFailure, match="r.json"):
        load_report(path)


def test_display_name():
    assert display_name("fabrikam") == "Fabrikam"
    assert display_name("acmeCorp") == "AcmeCorp"


def test_field_values_single_client_has_no_prefix():
    data = report()
    values = field_values(data, data["clients"][0])
    assert values["highlights"] == "- Shipped it"
    assert values["progress"] == ""
    assert set(values) == {*SECTIONS["report"], "blockers", "risks"}


def test_field_values_merge_prefix():
    clients = [
        {"client": "fabrikam", "level": "full", "hours_total": 2, "sections": {"highlights": [entry("Alpha")]}},
        {"client": "woodgrove", "level": "full", "hours_total": 3, "sections": {"highlights": [entry("Beta"), entry("Gamma")]}},
    ]
    data = report(clients)
    values = field_values(data, None)
    assert values["highlights"] == "- [Fabrikam] Alpha\n- [Woodgrove] Beta\n- [Woodgrove] Gamma"
    # one client picked out of a multi-client report stays unprefixed
    assert field_values(data, clients[1])["highlights"] == "- Beta\n- Gamma"


def test_blockers_risks_split():
    sections = {"blockers_and_risks": [
        entry("Waiting on VPN", ["mail:abc"], tag="blocker"),
        entry("Scope may grow", ["mail:abc"], tag="risk"),
        entry("Second block", ["mail:abc"], tag="blocker"),
    ]}
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": sections}])
    values = field_values(data, data["clients"][0])
    assert values["blockers"] == "- Waiting on VPN\n- Second block"
    assert values["risks"] == "- Scope may grow"
    assert values["blockers_and_risks"].count("\n") == 2


def test_standup_field_values():
    sections = {"done": [entry("Fixed login")], "blockers": [entry("No access", ["mail:abc"])]}
    data = report([{"client": "woodgrove", "level": "full", "hours_total": None, "sections": sections}], type="standup")
    values = field_values(data, data["clients"][0])
    assert set(values) == {"done", "today", "blockers"}
    assert values["blockers"] == "- No access"
    assert values["today"] == ""


OWNERS = {"git:woodgrove:portal:3f2a9c1": "woodgrove", "mail:abc": "fabrikam", "cal:1": None}


def two_client_selection(mode="client"):
    return selection({"woodgrove": "full", "fabrikam": "full"}, mode=mode)


def test_mapping_accepts_items_of_the_entry_client():
    clients = [
        {"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {"highlights": [entry()]}},
        {"client": "fabrikam", "level": "full", "hours_total": 1,
         "sections": {"highlights": [entry("m", ["mail:abc"])]}},
    ]
    assert validate_report(report(clients), two_client_selection(), OWNERS) == []


def test_item_of_another_client_refused():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1,
                "sections": {"highlights": [entry("leak", ["mail:abc"])]}}]
    errors = validate_report(report(clients), two_client_selection(), OWNERS)
    assert len(errors) == 1 and "mail:abc" in errors[0] and "another client" in errors[0]


def test_unassigned_entry_may_cite_only_items_with_no_client():
    combined = two_client_selection(mode="combined")
    ok = report(unassigned=[{"text": "Orphan", "items": ["cal:1"]}])
    assert validate_report(ok, combined, OWNERS) == []
    bad = report(unassigned=[{"text": "Orphan", "items": ["git:woodgrove:portal:3f2a9c1"]}])
    errors = validate_report(bad, combined, OWNERS)
    assert len(errors) == 1 and "git:woodgrove:portal:3f2a9c1" in errors[0]


def test_client_entry_may_not_cite_an_unassigned_item():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1,
                "sections": {"highlights": [entry("x", ["cal:1"])]}}]
    assert len(validate_report(report(clients), two_client_selection(), OWNERS)) == 1


def test_mapping_still_reports_unknown_ids():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1,
                "sections": {"highlights": [entry("x", ["ghost"])]}}]
    errors = validate_report(report(clients), two_client_selection(), OWNERS)
    assert len(errors) == 1 and "ghost" in errors[0] and "report-items.jsonl" in errors[0]


@pytest.mark.parametrize("report_type", ["report", "standup"])
@pytest.mark.parametrize("total", [None, "missing", "8", True])
def test_hours_client_needs_a_numeric_hours_total(report_type, total):
    client = {"client": "woodgrove", "level": "hours", "sections": {}}
    if total != "missing":
        client["hours_total"] = total
    errors = validate_report(report([client], type=report_type), selection({"woodgrove": "hours"}), ALLOWED)
    assert len(errors) == 1 and "hours_total" in errors[0]
    client["hours_total"] = 8
    assert validate_report(report([client], type=report_type), selection({"woodgrove": "hours"}), ALLOWED) == []


def test_full_client_may_leave_hours_total_empty():
    client = {"client": "woodgrove", "level": "full", "hours_total": None, "sections": {}}
    assert validate_report(report([client]), selection(), ALLOWED) == []


def row(date, client, task, hours, project="Portal", basis="meeting 30m", key=""):
    return {"date": date, "client": client, "project": project, "task": task, "task_key": key,
            "proposed_hours": hours, "final_hours": hours, "basis": basis, "items": ["a"], "confirmed_at": "t"}


def test_zero_hour_rows_are_left_out():
    rows = [row("2026-12-08", "acme", "A", 0.0), row("2026-12-08", "acme", "B", 1.0),
            row("2026-12-09", "globex", "C", 0.0), row("2026-12-09", "globex", "D", 0.0)]
    out = timesheet_rows_for(rows, {"acme": "full", "globex": "summary"})
    assert [(r["client"], r["final_hours"]) for r in out] == [("acme", 1.0)]


def test_zero_hour_rows_do_not_count_in_a_total_row():
    rows = [row("2026-12-08", "globex", "A", 0.0), row("2026-12-08", "globex", "B", 1.5)]
    (total,) = timesheet_rows_for(rows, {"globex": "hours"})
    assert (total["task"], total["final_hours"], total["proposed_hours"]) == ("Total", 1.5, 1.5)


def test_timesheet_rows_full_client_unchanged():
    rows = [row("2026-12-07", "woodgrove", "Login", 2.0), row("2026-12-07", "woodgrove", "Email", 0.5)]
    assert timesheet_rows_for(rows, {"woodgrove": "full"}) == rows


@pytest.mark.parametrize("level", ["summary", "hours"])
def test_timesheet_rows_collapse_per_day_below_full(level):
    rows = [
        row("2026-12-07", "fabrikam", "Call with Sam", 1.0, basis="meeting 1h"),
        row("2026-12-07", "woodgrove", "Login", 2.0),
        row("2026-12-07", "fabrikam", "Email", 0.25, basis="2 emails"),
        row("2026-12-08", "fabrikam", "Call with Sam", 0.5),
    ]
    out = timesheet_rows_for(rows, {"fabrikam": level, "woodgrove": "full"})
    assert [(r["date"], r["client"], r["task"], r["final_hours"]) for r in out] == [
        ("2026-12-07", "fabrikam", "Total", 1.25),
        ("2026-12-07", "woodgrove", "Login", 2.0),
        ("2026-12-08", "fabrikam", "Total", 0.5),
    ]
    total = out[0]
    assert total["project"] == "" and total["basis"] == "" and total["task_key"] == ""
    assert total["proposed_hours"] == 1.25 and total["items"] == []
    assert "Sam" not in str(out[0]) + str(out[2]) and "email" not in str(out[0])


def test_timesheet_rows_client_outside_the_report_refused():
    with pytest.raises(RuntimeFailure, match="other"):
        timesheet_rows_for([row("2026-12-07", "other", "t", 1)], {"woodgrove": "full"})


@pytest.mark.parametrize("level", ["full", "hours"])
def test_timesheet_row_without_final_hours_refused(level):
    bad = row("2026-12-07", "woodgrove", "t", 1)
    bad["final_hours"] = None
    with pytest.raises(RuntimeFailure, match="timesheet.py confirm"):
        timesheet_rows_for([bad], {"woodgrove": level})


@pytest.mark.parametrize("change, fragment", [
    ({"client": ["woodgrove"]}, "row 2 has no client name"),
    ({"client": None}, "row 2 has no client name"),
    ({"date": 20261207}, "row 2 has no date"),
    ({"proposed_hours": "lots"}, "row 2 has proposed_hours"),
    ({"final_hours": "2"}, "timesheet.py confirm"),
])
def test_wrong_typed_timesheet_rows_are_a_clean_error(change, fragment):
    rows = [row("2026-12-07", "woodgrove", "ok", 1.0), {**row("2026-12-07", "woodgrove", "bad", 1.0), **change}]
    for level in ("full", "hours"):
        with pytest.raises(RuntimeFailure, match=fragment):
            timesheet_rows_for(rows, {"woodgrove": level})


def test_a_row_that_is_not_an_object_is_a_clean_error():
    with pytest.raises(RuntimeFailure, match="row 2 is not an object"):
        timesheet_rows_for([row("2026-12-07", "woodgrove", "ok", 1.0), "oops"], {"woodgrove": "full"})


def test_a_malformed_row_never_lets_another_clients_row_through():
    rows = [row("2026-12-07", "fabrikam", "Secret call", 1.0), {**row("2026-12-07", "woodgrove", "x", 1.0), "client": []}]
    with pytest.raises(RuntimeFailure) as info:
        timesheet_rows_for(rows, {"woodgrove": "full"})
    assert "Secret call" not in str(info.value)


def test_uncited_entries_lists_every_entry_with_no_items():
    long_text = "x" * 100
    clients = [
        {"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {
            "highlights": [entry(), entry("31.5h, up from 28h last week", items=[])],
            "requests": [entry(long_text, items=[])]}},
        {"client": "fabrikam", "level": "full", "hours_total": None, "sections": {"progress": [entry("Nothing", items=[])]}},
    ]
    data = report(clients, unassigned=[entry("Loose end", items=[])])
    assert uncited_entries(data) == [
        ("woodgrove", "highlights", "31.5h, up from 28h last week"),
        ("woodgrove", "requests", "x" * 60),
        ("fabrikam", "progress", "Nothing"),
        ("Unassigned", "", "Loose end"),
    ]
    assert uncited_entries(report()) == []


def test_an_uncited_entry_is_still_accepted_but_never_widens_what_is_cited():
    # The ruling: no refusal for an empty `items`; the gate still refuses another client's item.
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {
        "highlights": [entry("no items", items=[]), entry("theirs", items=["flair:1"])]}}]
    owners = {"git:woodgrove:portal:3f2a9c1": "woodgrove", "flair:1": "fabrikam"}
    errors = validate_report(report(clients), selection(), owners)
    assert len(errors) == 1 and "flair:1" in errors[0] and "another client" in errors[0]


def test_next_steps_is_refused_with_the_replacement():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {"next_steps": [entry("n")]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1
    assert "next_steps was replaced by action_items and focus" in errors[0]
    assert "unknown section" not in errors[0]


def test_summary_focus_entry_must_cite_an_item():
    clients = [{"client": "woodgrove", "level": "summary", "hours_total": None,
                "sections": {"focus": [entry("Next week: ship it", items=[])]}}]
    errors = validate_report(report(clients), selection({"woodgrove": "summary"}), ALLOWED)
    assert len(errors) == 1
    assert "woodgrove" in errors[0] and "focus #1" in errors[0] and "must cite at least one item" in errors[0]
    clients[0]["sections"]["focus"] = [entry("Next week: ship it", items=["git:woodgrove:portal:3f2a9c1"])]
    owners = {"git:woodgrove:portal:3f2a9c1": "woodgrove", "mail:abc": "woodgrove", "cal:1": "woodgrove"}
    assert validate_report(report(clients), selection({"woodgrove": "summary"}), owners) == []
    assert validate_report(report(clients), selection({"woodgrove": "summary"}), ALLOWED) == []


def test_full_focus_entry_may_be_uncited():
    clients = [{"client": "woodgrove", "level": "full", "hours_total": None,
                "sections": {"focus": [entry("Next week: ship it", items=[])]}}]
    assert validate_report(report(clients), selection(), ALLOWED) == []
    assert uncited_entries(report(clients)) == [("woodgrove", "focus", "Next week: ship it")]


def test_report_claiming_full_cannot_skip_the_summary_focus_rule():
    # the selection says summary; the report's own `full` neither widens the level nor excuses an uncited focus
    clients = [{"client": "woodgrove", "level": "full", "hours_total": None,
                "sections": {"focus": [entry("Next week: ship it", items=[])]}}]
    errors = validate_report(report(clients), selection({"woodgrove": "summary"}), ALLOWED)
    assert len(errors) == 2
    assert "level 'full' differs from the selection's 'summary'" in errors[0]
    assert "focus #1" in errors[1] and "must cite at least one item" in errors[1]


def test_summary_focus_rule_keeps_other_errors():
    owners = {"git:woodgrove:portal:3f2a9c1": "woodgrove", "git:acme:api:1": "acme"}
    clients = [{"client": "woodgrove", "level": "summary", "hours_total": None,
                "sections": {"focus": [entry("Next week", items=["git:acme:api:1"]),
                                       entry("Elsewhere", items=["not-in-the-run"])]}}]
    errors = validate_report(report(clients), selection({"woodgrove": "summary"}), owners)
    assert len(errors) == 2
    assert "belongs to another client" in errors[0] and "git:acme:api:1" in errors[0]
    assert "is not in report-items.jsonl" in errors[1] and "not-in-the-run" in errors[1]
    assert not any("must cite" in e for e in errors)


def test_summary_level_allows_focus_not_action_items():
    assert LEVEL_SECTIONS["report"]["summary"] == ("highlights", "progress", "focus")
    assert SECTIONS["report"][-2:] == ("action_items", "focus")
    clients = [{"client": "woodgrove", "level": "summary", "hours_total": None,
                "sections": {"action_items": [entry("Reply to Sam")]}}]
    errors = validate_report(report(clients), selection({"woodgrove": "summary"}), ALLOWED)
    assert len(errors) == 1
    assert "action_items" in errors[0] and "beyond the 'summary' level" in errors[0]


# --------------------------------------------------------------------------- render.py .html and draft

def test_other_clients_items_never_reach_the_html_or_the_draft(tmp_path, run_script, monkeypatch, capsys):
    """The `.html` and the Outlook draft carry only the selection's clients, though the run holds another's item."""
    from rendertools import (
        ITEM, draft_args, fake_outlook, good_report, make_run, rendered_html, run_draft, save_draft_config,
    )
    from ws.items import Item

    save_draft_config()
    secret = Item(id="git:fabrikam:app:aaaaaaa", kind="commit", start="2026-12-08T11:00:00+00:00", end=None,
                  client="fabrikam", source="git", title="Confidential fabrikam roadmap")
    run, path = make_run(tmp_path, good_report(), mode="audience", name="team", items=[ITEM, secret])
    html = rendered_html(run_script, run, path, tmp_path)
    reviewed = html.read_text(encoding="utf-8")
    assert "Shipped login" in reviewed
    assert "Confidential" not in reviewed and "fabrikam" not in reviewed.lower()
    store = fake_outlook(monkeypatch)
    code, out, err = run_draft(capsys, *draft_args(run, path, html))
    assert code == 0, err
    body = store.items.mail.HTMLBody
    assert "Shipped login" in body
    assert "Confidential" not in body and "fabrikam" not in body.lower()


def test_a_report_citing_another_clients_item_gets_no_html_or_draft(tmp_path, run_script, monkeypatch, capsys):
    """A report entry that cites another client's item is refused before any `.html` or draft exists."""
    from rendertools import (
        ITEM, draft_args, good_report, make_run, no_com_call, run_draft, save_draft_config,
    )
    from ws.items import Item

    save_draft_config()
    secret = Item(id="git:fabrikam:app:aaaaaaa", kind="commit", start="2026-12-08T11:00:00+00:00", end=None,
                  client="fabrikam", source="git", title="Confidential fabrikam roadmap")
    report = good_report(items=(ITEM.id, secret.id))
    run, path = make_run(tmp_path, report, mode="audience", name="team", items=[ITEM, secret])
    out = tmp_path / "html-out"
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", out / "r.html")
    assert result.returncode == 1 and secret.id in result.stderr
    assert not out.exists() or not any(out.iterdir())
    no_com_call(monkeypatch)
    (tmp_path / "r.html").write_text("<p>x</p>", encoding="utf-8")
    code, stdout, err = run_draft(capsys, *draft_args(run, path, tmp_path / "r.html"))
    assert code == 1 and stdout == "" and secret.id in err
