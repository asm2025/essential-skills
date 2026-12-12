from ws.render_md import report_to_markdown

STATES = [
    {"source": "git", "client": "vigilix", "target": "portal", "status": "ok", "count": 7, "reason": None},
    {"source": "git", "client": "vigilix", "target": "api", "status": "ok", "count": 5, "reason": None},
    {"source": "outlook-desktop", "client": "vigilix", "target": "", "status": "ok", "count": 40, "reason": None},
    {"source": "graph", "client": "vigilix", "target": "", "status": "skipped", "count": 0,
     "reason": "admin consent required"},
    {"source": "fathom", "client": "vigilix", "target": "", "status": "ok", "count": 0, "reason": None},
]


def entry(text, items=("git:1",), tag=None, link=None):
    return {"text": text, "items": list(items), "tag": tag, "link": link}


def report(clients, type="report", unassigned=None):
    data = {"version": 1, "type": type, "language": "English",
            "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "Week of Dec 7, 2026"}, "clients": clients}
    if unassigned is not None:
        data["unassigned"] = unassigned
    return data


def test_sources_line_and_order():
    sections = {
        "next_steps": [entry("Plan release")],
        "highlights": [entry("Shipped login")],
        "blockers_and_risks": [entry("No VPN", tag="blocker"), entry("Scope creep", tag="risk")],
        "progress": [],
        "requests": [entry("Reply to Sam", link="https://mail.example/1")],
    }
    data = report([{"client": "vigilix", "level": "full", "hours_total": 31.5, "sections": sections}])
    text = report_to_markdown(data, STATES, None)
    lines = text.splitlines()
    assert lines[0] == "Sources: git ok (12), outlook-desktop ok (40), graph skipped: admin consent required, fathom ok (0)"
    assert "# Report — Week of Dec 7, 2026" in lines
    assert "## Vigilix" in lines
    headings = [line for line in lines if line.startswith("### ")]
    assert headings == ["### Highlights", "### Blockers and risks", "### Requests and notifications", "### Next steps"]
    assert "- Shipped login" in lines
    assert "- Blocker: No VPN" in lines
    assert "- Risk: Scope creep" in lines
    assert "- Reply to Sam ([link](https://mail.example/1))" in lines
    assert "Hours:" not in text
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_sources_line_splits_mixed_states():
    states = [
        {"source": "git", "client": "acme", "target": "", "status": "ok", "count": 3, "reason": None},
        {"source": "git", "client": "beta", "target": "", "status": "skipped", "count": 0, "reason": "not configured"},
        {"source": "graph", "client": "acme", "target": "inbox", "status": "ok", "count": 2, "reason": None},
        {"source": "graph", "client": "acme", "target": "sent", "status": "skipped", "count": 0, "reason": "denied"},
    ]
    data = report([])
    first = report_to_markdown(data, states, None).splitlines()[0]
    assert first == ("Sources: git acme ok (3), git beta skipped: not configured, "
                     "graph acme inbox ok (2), graph acme sent skipped: denied")


def test_no_states():
    assert report_to_markdown(report([]), [], None).splitlines()[0] == "Sources: none"


def test_hours_client_line():
    data = report([
        {"client": "flairstech", "level": "hours", "hours_total": 12.0, "sections": {}},
        {"client": "vigilix", "level": "full", "hours_total": 3, "sections": {"highlights": [entry("A")]}},
    ])
    lines = report_to_markdown(data, STATES, None).splitlines()
    index = lines.index("## Flairstech")
    assert lines[index + 2] == "Hours: 12"
    assert "### Highlights" not in lines[index:index + 4]


def test_hours_decimal():
    data = report([{"client": "flairstech", "level": "hours", "hours_total": 12.25, "sections": {}}])
    assert "Hours: 12.25" in report_to_markdown(data, [], None).splitlines()


def test_standup_headings():
    sections = {"blockers": [entry("No access")], "done": [entry("Fixed")], "today": [entry("Review")]}
    data = report([{"client": "vigilix", "level": "full", "hours_total": None, "sections": sections}], type="standup")
    lines = report_to_markdown(data, [], None).splitlines()
    assert "# Standup — Week of Dec 7, 2026" in lines
    assert [x for x in lines if x.startswith("### ")] == ["### Done", "### Today", "### Blockers"]
    assert "- Blocker: No access" not in lines


def test_unassigned_section():
    data = report([], unassigned=[{"text": "Orphan mail", "items": ["m"]}])
    lines = report_to_markdown(data, [], None).splitlines()
    assert "## Unassigned" in lines and "- Orphan mail" in lines


def test_timesheet_table_total():
    rows = [
        {"date": "2026-12-07", "client": "vigilix", "project": "Portal", "task": "VIG-1 | Login", "task_key": "VIG-1",
         "proposed_hours": 2.0, "final_hours": 2.5, "basis": "commits 10:05–12:40, estimated", "items": [],
         "confirmed_at": "x"},
        {"date": "2026-12-08", "client": "vigilix", "project": "Portal", "task": "Standup", "task_key": "",
         "proposed_hours": 0.5, "final_hours": 0.5, "basis": "meeting 30m", "items": [], "confirmed_at": "x"},
    ]
    data = report([{"client": "vigilix", "level": "full", "hours_total": 3.0, "sections": {}}], type="timesheet")
    lines = report_to_markdown(data, STATES, rows).splitlines()
    assert "# Timesheet — Week of Dec 7, 2026" in lines
    assert "| Date | Client | Project | Task | Hours | Basis |" in lines
    assert "| --- | --- | --- | --- | ---: | --- |" in lines
    assert "| 2026-12-07 | Vigilix | Portal | VIG-1 \\| Login | 2.5 | commits 10:05–12:40, estimated |" in lines
    assert "| **Total** |  |  |  | **3** |  |" in lines


def test_timesheet_without_rows_is_an_error():
    import pytest
    from ws.cli import RuntimeFailure

    data = report([], type="timesheet")
    with pytest.raises(RuntimeFailure, match="timesheet"):
        report_to_markdown(data, [], None)


def test_arabic_text_passthrough():
    text = "إطلاق صفحة تسجيل الدخول"
    data = report([{"client": "vigilix", "level": "full", "hours_total": 1, "sections": {"highlights": [entry(text)]}}])
    data["language"] = "Arabic"
    assert f"- {text}" in report_to_markdown(data, [], None).splitlines()
