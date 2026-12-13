"""The chat answer as Markdown. `render.py file` writes the same text for a `.md` file."""

import re
from urllib.parse import urlsplit

from ws.cli import RuntimeFailure
from ws.report import SECTIONS, display_name, final_hours, timesheet_rows_for

TITLES = {"report": "Report", "standup": "Standup", "timesheet": "Timesheet"}

HEADINGS = {
    "highlights": "Highlights",
    "progress": "Progress",
    "meetings": "Meetings and decisions",
    "blockers_and_risks": "Blockers and risks",
    "requests": "Requests and notifications",
    "action_items": "Action items",
    "focus": "Focus",
    "done": "Done",
    "today": "Today",
    "blockers": "Blockers",
}


def fmt_hours(value) -> str:
    """12.0 -> `12`, 2.5 -> `2.5`, 0.1 + 0.2 -> `0.3`."""
    return f"{round(float(value), 2):g}"


def _group_label(parts: list) -> str:
    return " ".join(p for p in parts if p)


def _describe(states: list) -> str:
    if states[0]["status"] == "ok":
        return f"ok ({sum(int(s.get('count') or 0) for s in states)})"
    return f"skipped: {states[0].get('reason') or 'no reason given'}"


def _same_status(states: list) -> bool:
    first = states[0]
    if any(s["status"] != first["status"] for s in states):
        return False
    return first["status"] == "ok" or len({s.get("reason") for s in states}) == 1


def _group(states: list, key: str) -> dict:
    groups: dict = {}
    for state in states:
        groups.setdefault(state.get(key) or "", []).append(state)
    return groups


def sources_line(states: list) -> str:
    """`Sources: git ok (12), graph skipped: admin consent required`.

    One entry per source when all its states share a status; otherwise one per client, and one per
    target when a client's own targets differ.
    """
    if not states:
        return "Sources: none"
    entries = []
    for source, source_states in _group(states, "source").items():
        if _same_status(source_states):
            entries.append(f"{source} {_describe(source_states)}")
            continue
        for client, client_states in _group(source_states, "client").items():
            if _same_status(client_states):
                entries.append(_group_label([source, client, _describe(client_states)]))
                continue
            for target, target_states in _group(client_states, "target").items():
                entries.append(_group_label([source, client, target, _describe(target_states)]))
    return "Sources: " + ", ".join(entries)


SAFE_LINK_SCHEMES = ("http", "https", "mailto", "file")
EMAIL_LINK_SCHEMES = ("http", "https", "mailto")


def _safe_link(link, schemes=SAFE_LINK_SCHEMES) -> str | None:
    """The link when its scheme is one of `schemes` (any case); otherwise None, so the text is shown
    without a link (`javascript:` and `data:` links never reach the Markdown). `file:` is allowed for
    chat and files, where a transcript item links its path; an email does not carry it."""
    if not isinstance(link, str) or not link.strip():
        return None
    try:
        scheme = urlsplit(link.strip()).scheme.lower()
    except ValueError:
        return None
    return link if scheme in schemes else None


def _entry_line(entry: dict, section: str, schemes=SAFE_LINK_SCHEMES) -> str:
    """One bullet. Deliberately unlike `report.field_values`, which has no tag prefix: a target cell
    keeps `{blockers}` and `{risks}` apart by field, while the chat answer shows the tag inline."""
    text = re.sub(r"\s*[\r\n]+\s*", " ", entry["text"]).strip()
    if section == "blockers_and_risks" and entry.get("tag"):
        text = f"{entry['tag'].capitalize()}: {text}"
    link = _safe_link(entry.get("link"), schemes)
    if link:
        if re.search(r"[\s)]", link):
            plain = re.sub(r"[\r\n]+", " ", link)
            text = f"{text} (<{plain}>)"
        else:
            text = f"{text} ([link]({link}))"
    return f"- {text}"


def _cell(value) -> str:
    return str(value if value is not None else "").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _timesheet_table(rows: list) -> list:
    lines = ["| Date | Client | Project | Task | Hours | Basis |", "| --- | --- | --- | --- | ---: | --- |"]
    total = 0.0
    for row in rows:
        hours = final_hours(row)
        total += float(hours)
        cells = [row.get("date"), display_name(row.get("client") or ""), row.get("project"), row.get("task"),
                 fmt_hours(hours), row.get("basis")]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    lines.append(f"| **Total** |  |  |  | **{fmt_hours(total)}** |  |")
    return lines


def report_to_markdown(report: dict, states: list, timesheet: list | None, ahead_labels: dict | None = None, *,
                       for_email: bool = False) -> str:
    """`ahead_labels` maps client -> the label of the period ahead (run.json `ahead_label`); the focus
    heading reads `Focus for <label>`, or just `Focus` when the client has none. `for_email=True`
    makes the email body: no `Sources:` line (the text starts at the `# ...` heading) and no entry link
    that is not an http, https, or mailto link (a transcript's `file:` path means nothing to the reader)."""
    report_type = report.get("type", "report")
    out = [] if for_email else [sources_line(states), ""]
    schemes = EMAIL_LINK_SCHEMES if for_email else SAFE_LINK_SCHEMES
    out.append(f"# {TITLES.get(report_type, 'Report')} — {report['period']['label']}")
    if report_type == "timesheet":
        if timesheet is None:
            raise RuntimeFailure("a timesheet report needs timesheet.json; run timesheet.py confirm first")
        levels = {c["client"]: c["level"] for c in report.get("clients") or []}
        out += ["", *_timesheet_table(timesheet_rows_for(timesheet, levels))]
        return "\n".join(out) + "\n"

    for client in report.get("clients") or []:
        out += ["", f"## {display_name(client['client'])}"]
        if client.get("level") == "hours":
            out += ["", f"Hours: {fmt_hours(client.get('hours_total') or 0)}"]
        sections = client.get("sections") or {}
        for section in SECTIONS.get(report_type, ()):
            entries = sections.get(section) or []
            if entries:
                heading = HEADINGS[section]
                if section == "focus" and (ahead_labels or {}).get(client["client"]):
                    heading = f"{heading} for {ahead_labels[client['client']]}"
                out += ["", f"### {heading}", *(_entry_line(e, section, schemes) for e in entries)]
    unassigned = report.get("unassigned") or []
    if unassigned:
        out += ["", "## Unassigned", *(_entry_line(e, "", schemes) for e in unassigned)]
    return "\n".join(out) + "\n"
