import copy

import pytest

from ws.cli import RuntimeFailure
from ws.report import LEVEL_SECTIONS, SECTIONS, display_name, field_values, load_report, validate_report

ALLOWED = {"git:portal:3f2a9c1", "mail:abc", "cal:1"}


def selection(levels=None, mode="client"):
    return {"mode": mode, "name": "vigilix", "levels": levels or {"vigilix": "full"}, "counts": {},
            "unassigned": 0, "dropped_other_clients": 0, "duplicate_ids": []}


def entry(text="Shipped it", items=("git:portal:3f2a9c1",), tag=None, link=None):
    return {"text": text, "items": list(items), "tag": tag, "link": link}


def report(clients=None, type="report", unassigned=None):
    data = {
        "version": 1, "type": type, "language": "English",
        "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "Week of Dec 7, 2026"},
        "clients": clients if clients is not None else [
            {"client": "vigilix", "level": "full", "hours_total": 31.5, "sections": {"highlights": [entry()]}}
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
        "requests": [entry("q", ["mail:abc"], link="https://x.example/1")], "next_steps": [entry("n")],
    }
    clients = [{"client": "vigilix", "level": "full", "hours_total": None, "sections": sections}]
    assert validate_report(report(clients), selection(), ALLOWED) == []


def test_section_beyond_level():
    clients = [{"client": "vigilix", "level": "summary", "hours_total": 1,
                "sections": {"highlights": [entry()], "meetings": [entry("m", ["cal:1"])]}}]
    errors = validate_report(report(clients), selection({"vigilix": "summary"}), ALLOWED)
    assert len(errors) == 1
    assert "meetings" in errors[0] and "summary" in errors[0]


def test_hours_level_keeps_no_section():
    clients = [{"client": "vigilix", "level": "hours", "hours_total": 8, "sections": {"highlights": [entry()]}}]
    errors = validate_report(report(clients), selection({"vigilix": "hours"}), ALLOWED)
    assert len(errors) == 1 and "highlights" in errors[0]
    clients[0]["sections"] = {}
    assert validate_report(report(clients), selection({"vigilix": "hours"}), ALLOWED) == []


def test_unknown_section_for_type():
    clients = [{"client": "vigilix", "level": "full", "hours_total": 1, "sections": {"done": [entry()]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "done" in errors[0] and "unknown" in errors[0]


def test_standup_levels():
    assert LEVEL_SECTIONS["standup"]["full"] == ("done", "today", "blockers")
    assert LEVEL_SECTIONS["standup"]["summary"] == ("done",)
    assert LEVEL_SECTIONS["standup"]["hours"] == ()
    clients = [{"client": "vigilix", "level": "summary", "hours_total": None,
                "sections": {"done": [entry()], "today": [entry("t")]}}]
    errors = validate_report(report(clients, type="standup"), selection({"vigilix": "summary"}), ALLOWED)
    assert len(errors) == 1 and "today" in errors[0]


def test_timesheet_has_no_sections():
    assert SECTIONS["timesheet"] == ()
    clients = [{"client": "vigilix", "level": "full", "hours_total": 8, "sections": {}}]
    assert validate_report(report(clients, type="timesheet"), selection(), ALLOWED) == []
    clients[0]["sections"] = {"highlights": [entry()]}
    assert validate_report(report(clients, type="timesheet"), selection(), ALLOWED)


def test_foreign_item_id():
    clients = [{"client": "vigilix", "level": "full", "hours_total": 1,
                "sections": {"highlights": [entry(items=["git:portal:3f2a9c1", "jira:HOURS-ONLY-1"])]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "jira:HOURS-ONLY-1" in errors[0]


def test_client_not_selected():
    clients = [{"client": "flairstech", "level": "full", "hours_total": 1, "sections": {"highlights": [entry()]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "flairstech" in errors[0]


def test_level_differs_from_selection():
    clients = [{"client": "vigilix", "level": "full", "hours_total": 1, "sections": {"meetings": [entry("m", ["cal:1"])]}}]
    errors = validate_report(report(clients), selection({"vigilix": "summary"}), ALLOWED)
    assert any("level" in e and "summary" in e for e in errors)
    # the selection's level still limits the sections, so the lie does not open them
    assert any("meetings" in e for e in errors)


def test_tag_misplaced():
    clients = [{"client": "vigilix", "level": "full", "hours_total": 1,
                "sections": {"highlights": [entry(tag="risk")]}}]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) == 1 and "tag" in errors[0]


def test_tag_required_and_limited_in_blockers_and_risks():
    clients = [{"client": "vigilix", "level": "full", "hours_total": 1,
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
        {"client": "flairstech", "level": "full", "hours_total": 1, "sections": {"highlights": [entry(items=["x"])]}},
        {"client": "vigilix", "level": "full", "hours_total": 1, "sections": {"bogus": [entry()]}},
    ]
    errors = validate_report(report(clients), selection(), ALLOWED)
    assert len(errors) >= 3


def test_malformed_shapes_are_errors_not_crashes():
    assert validate_report([], selection(), ALLOWED)
    assert validate_report({"version": 2, "type": "memo", "clients": "x", "period": 3}, selection(), ALLOWED)
    data = report([{"client": "vigilix", "level": "full", "sections": {"highlights": ["plain"]}}])
    assert validate_report(data, selection(), ALLOWED)
    data = report([{"client": "vigilix", "level": "full", "sections": {"highlights": [{"text": "", "items": "git"}]}}])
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
    assert display_name("flairstech") == "Flairstech"
    assert display_name("acmeCorp") == "AcmeCorp"


def test_field_values_single_client_has_no_prefix():
    data = report()
    values = field_values(data, data["clients"][0])
    assert values["highlights"] == "- Shipped it"
    assert values["progress"] == ""
    assert set(values) == {*SECTIONS["report"], "blockers", "risks"}


def test_field_values_merge_prefix():
    clients = [
        {"client": "flairstech", "level": "full", "hours_total": 2, "sections": {"highlights": [entry("Alpha")]}},
        {"client": "vigilix", "level": "full", "hours_total": 3, "sections": {"highlights": [entry("Beta"), entry("Gamma")]}},
    ]
    data = report(clients)
    values = field_values(data, None)
    assert values["highlights"] == "- [Flairstech] Alpha\n- [Vigilix] Beta\n- [Vigilix] Gamma"
    # one client picked out of a multi-client report stays unprefixed
    assert field_values(data, clients[1])["highlights"] == "- Beta\n- Gamma"


def test_blockers_risks_split():
    sections = {"blockers_and_risks": [
        entry("Waiting on VPN", ["mail:abc"], tag="blocker"),
        entry("Scope may grow", ["mail:abc"], tag="risk"),
        entry("Second block", ["mail:abc"], tag="blocker"),
    ]}
    data = report([{"client": "vigilix", "level": "full", "hours_total": 1, "sections": sections}])
    values = field_values(data, data["clients"][0])
    assert values["blockers"] == "- Waiting on VPN\n- Second block"
    assert values["risks"] == "- Scope may grow"
    assert values["blockers_and_risks"].count("\n") == 2


def test_standup_field_values():
    sections = {"done": [entry("Fixed login")], "blockers": [entry("No access", ["mail:abc"])]}
    data = report([{"client": "vigilix", "level": "full", "hours_total": None, "sections": sections}], type="standup")
    values = field_values(data, data["clients"][0])
    assert set(values) == {"done", "today", "blockers"}
    assert values["blockers"] == "- No access"
    assert values["today"] == ""
