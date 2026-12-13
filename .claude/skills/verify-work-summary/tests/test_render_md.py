from ws.render_md import report_to_markdown

STATES = [
    {"source": "git", "client": "woodgrove", "target": "portal", "status": "ok", "count": 7, "reason": None},
    {"source": "git", "client": "woodgrove", "target": "api", "status": "ok", "count": 5, "reason": None},
    {"source": "outlook-desktop", "client": "woodgrove", "target": "", "status": "ok", "count": 40, "reason": None},
    {"source": "graph", "client": "woodgrove", "target": "", "status": "skipped", "count": 0,
     "reason": "admin consent required"},
    {"source": "fathom", "client": "woodgrove", "target": "", "status": "ok", "count": 0, "reason": None},
]


def entry(text, items=("git:woodgrove:portal:1",), tag=None, link=None):
    return {"text": text, "items": list(items), "tag": tag, "link": link}


def report(clients, type="report", unassigned=None):
    data = {"version": 1, "type": type, "language": "English",
            "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "Week of Dec 7, 2026"}, "clients": clients}
    if unassigned is not None:
        data["unassigned"] = unassigned
    return data


def test_sources_line_and_order():
    sections = {
        "action_items": [entry("Plan release")],
        "highlights": [entry("Shipped login")],
        "blockers_and_risks": [entry("No VPN", tag="blocker"), entry("Scope creep", tag="risk")],
        "progress": [],
        "requests": [entry("Reply to Sam", link="https://mail.example/1")],
    }
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 31.5, "sections": sections}])
    text = report_to_markdown(data, STATES, None)
    lines = text.splitlines()
    assert lines[0] == "Sources: git ok (12), outlook-desktop ok (40), graph skipped: admin consent required, fathom ok (0)"
    assert "# Report — Week of Dec 7, 2026" in lines
    assert "## Woodgrove" in lines
    headings = [line for line in lines if line.startswith("### ")]
    assert headings == ["### Highlights", "### Blockers and risks", "### Requests and notifications", "### Action items"]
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
        {"client": "fabrikam", "level": "hours", "hours_total": 12.0, "sections": {}},
        {"client": "woodgrove", "level": "full", "hours_total": 3, "sections": {"highlights": [entry("A")]}},
    ])
    lines = report_to_markdown(data, STATES, None).splitlines()
    index = lines.index("## Fabrikam")
    assert lines[index + 2] == "Hours: 12"
    assert "### Highlights" not in lines[index:index + 4]


def test_hours_decimal():
    data = report([{"client": "fabrikam", "level": "hours", "hours_total": 12.25, "sections": {}}])
    assert "Hours: 12.25" in report_to_markdown(data, [], None).splitlines()


def test_standup_headings():
    sections = {"blockers": [entry("No access")], "done": [entry("Fixed")], "today": [entry("Review")]}
    data = report([{"client": "woodgrove", "level": "full", "hours_total": None, "sections": sections}], type="standup")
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
        {"date": "2026-12-07", "client": "woodgrove", "project": "Portal", "task": "VIG-1 | Login", "task_key": "VIG-1",
         "proposed_hours": 2.0, "final_hours": 2.5, "basis": "commits 10:05–12:40, estimated", "items": [],
         "confirmed_at": "x"},
        {"date": "2026-12-08", "client": "woodgrove", "project": "Portal", "task": "Standup", "task_key": "",
         "proposed_hours": 0.5, "final_hours": 0.5, "basis": "meeting 30m", "items": [], "confirmed_at": "x"},
    ]
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 3.0, "sections": {}}], type="timesheet")
    lines = report_to_markdown(data, STATES, rows).splitlines()
    assert "# Timesheet — Week of Dec 7, 2026" in lines
    assert "| Date | Client | Project | Task | Hours | Basis |" in lines
    assert "| --- | --- | --- | --- | ---: | --- |" in lines
    assert "| 2026-12-07 | Woodgrove | Portal | VIG-1 \\| Login | 2.5 | commits 10:05–12:40, estimated |" in lines
    assert "| **Total** |  |  |  | **3** |  |" in lines


def test_timesheet_without_rows_is_an_error():
    import pytest
    from ws.cli import RuntimeFailure

    data = report([], type="timesheet")
    with pytest.raises(RuntimeFailure, match="timesheet"):
        report_to_markdown(data, [], None)


def test_arabic_text_passthrough():
    text = "إطلاق صفحة تسجيل الدخول"
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {"highlights": [entry(text)]}}])
    data["language"] = "Arabic"
    assert f"- {text}" in report_to_markdown(data, [], None).splitlines()


def ts_row(date, client, task, hours, basis="meeting 30m", final="same"):
    return {"date": date, "client": client, "project": "Portal", "task": task, "task_key": "",
            "proposed_hours": hours, "final_hours": hours if final == "same" else final, "basis": basis,
            "items": [], "confirmed_at": "x"}


def test_timesheet_table_collapses_rows_below_full():
    rows = [
        ts_row("2026-12-07", "fabrikam", "Call with Sam", 1.0),
        ts_row("2026-12-07", "fabrikam", "Email", 0.25, basis="2 emails"),
        ts_row("2026-12-07", "woodgrove", "Login", 2.0),
    ]
    data = report([
        {"client": "fabrikam", "level": "summary", "hours_total": 1.25, "sections": {}},
        {"client": "woodgrove", "level": "full", "hours_total": 2.0, "sections": {}},
    ], type="timesheet")
    text = report_to_markdown(data, [], rows)
    lines = text.splitlines()
    assert "| 2026-12-07 | Fabrikam |  | Total | 1.25 |  |" in lines
    assert "| 2026-12-07 | Woodgrove | Portal | Login | 2 | meeting 30m |" in lines
    assert "| **Total** |  |  |  | **3.25** |  |" in lines
    assert "Sam" not in text and "emails" not in text


def test_timesheet_row_outside_the_report_refused():
    import pytest
    from ws.cli import RuntimeFailure

    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {}}], type="timesheet")
    with pytest.raises(RuntimeFailure, match="other"):
        report_to_markdown(data, [], [ts_row("2026-12-07", "other", "t", 1)])


def test_timesheet_row_without_final_hours_refused():
    import pytest
    from ws.cli import RuntimeFailure

    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": {}}], type="timesheet")
    with pytest.raises(RuntimeFailure, match="timesheet.py confirm"):
        report_to_markdown(data, [], [ts_row("2026-12-07", "woodgrove", "t", 1, final=None)])


def test_entry_text_newlines_collapse():
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1,
                    "sections": {"highlights": [entry("Line one\nline two\r\n\r\n  line three")]}}])
    lines = report_to_markdown(data, [], None).splitlines()
    assert "- Line one line two line three" in lines


def test_link_rendering_is_safe():
    sections = {"requests": [
        entry("ok", link="https://x.example/a"),
        entry("paren", link="https://x.example/a(1)b)c"),
        entry("space", link="https://x.example/a b"),
    ]}
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": sections}])
    lines = report_to_markdown(data, [], None).splitlines()
    assert "- ok ([link](https://x.example/a))" in lines
    assert "- paren (<https://x.example/a(1)b)c>)" in lines
    assert "- space (<https://x.example/a b>)" in lines


def test_only_safe_link_schemes_are_rendered_as_links():
    sections = {"requests": [
        entry("web", link="HTTP://x.example/a"),
        entry("mail", link="mailto:sam@x.example"),
        entry("file", link="file:///D:/notes/a.txt"),
        entry("script", link="javascript:alert(1)"),
        entry("data", link="data:text/html;base64,AAAA"),
        entry("relative", link="//evil.example/x"),
        entry("bare", link="not a url"),
    ]}
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": sections}])
    lines = report_to_markdown(data, [], None).splitlines()
    assert "- web ([link](HTTP://x.example/a))" in lines
    assert "- mail ([link](mailto:sam@x.example))" in lines
    assert "- file ([link](file:///D:/notes/a.txt))" in lines
    for plain in ("script", "data", "relative", "bare"):
        assert f"- {plain}" in lines  # the text stays, the link is left out
    assert "javascript" not in "\n".join(lines) and "data:" not in "\n".join(lines)


def _focus_report():
    sections = {"action_items": [entry("Reply to Sam")], "focus": [entry("Ship the portal")]}
    return report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": sections}])


def test_focus_heading_uses_the_ahead_label():
    lines = report_to_markdown(_focus_report(), [], None, {"woodgrove": "the week of Dec 14"}).splitlines()
    assert "### Action items" in lines
    assert "### Focus for the week of Dec 14" in lines
    assert lines.index("### Action items") < lines.index("### Focus for the week of Dec 14")


def test_focus_heading_without_a_label():
    for labels in (None, {}, {"acme": "the week of Dec 14"}):
        lines = report_to_markdown(_focus_report(), [], None, labels).splitlines()
        assert "### Focus" in lines
        assert not any(line.startswith("### Focus for") for line in lines)


def test_markdown_without_sources_starts_at_heading():
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 3.0,
                    "sections": {"highlights": [entry("Shipped login")]}}])
    text = report_to_markdown(data, STATES, None, for_email=True)
    assert text.startswith("# Report — ")
    assert "Sources:" not in text
    assert text == report_to_markdown(data, STATES, None).split("\n\n", 1)[1]


def test_for_email_leaves_out_sources_and_links_that_are_not_web_or_mail():
    sections = {"requests": [
        entry("web", link="https://x.example/a"),
        entry("mail", link="mailto:sam@x.example"),
        entry("file", link="file:///D:/My Transcripts/a.txt"),
        entry("fileplain", link="file:///D:/Transcripts/a.txt"),
    ]}
    data = report([{"client": "woodgrove", "level": "full", "hours_total": 1, "sections": sections}])
    text = report_to_markdown(data, STATES, None, for_email=True)
    lines = text.splitlines()
    assert text.startswith("# Report — ") and "Sources:" not in text
    assert "- web ([link](https://x.example/a))" in lines
    assert "- mail ([link](mailto:sam@x.example))" in lines
    assert "- file" in lines and "- fileplain" in lines
    assert "file:" not in text
    # chat and .md keep the file link
    assert "file:///D:/Transcripts/a.txt" in report_to_markdown(data, STATES, None)
