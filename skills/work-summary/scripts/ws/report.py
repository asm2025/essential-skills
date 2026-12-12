"""The report file the agent writes, its validation, and the field values targets and Markdown use.

`validate_report` is the second half of the privacy gate (after `assign.py`): a report may cite only
item ids that `report-items.jsonl` holds, name only the clients of the selection, and carry only the
sections its level allows. Every problem is listed, never just the first.
"""

import json
from datetime import date
from pathlib import Path

from ws.cli import RuntimeFailure

VERSION = 1
TAGS = ("blocker", "risk")

SECTIONS = {
    "report": ("highlights", "progress", "meetings", "blockers_and_risks", "requests", "next_steps"),
    "standup": ("done", "today", "blockers"),
    "timesheet": (),
}

LEVEL_SECTIONS = {
    "report": {"full": SECTIONS["report"], "summary": ("highlights", "progress"), "hours": ()},
    "standup": {"full": SECTIONS["standup"], "summary": ("done",), "hours": ()},
    "timesheet": {"full": (), "summary": (), "hours": ()},
}

LEVELS = ("full", "summary", "hours")


def display_name(client: str) -> str:
    """The client key with its first letter capitalized (`flairstech` -> `Flairstech`)."""
    return client[:1].upper() + client[1:]


def load_report(path) -> dict:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeFailure(f"cannot read the report file {path}: {exc}") from exc
    except ValueError as exc:
        raise RuntimeFailure(f"the report file {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeFailure(f"the report file {path} is not a JSON object")
    return data


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_entry(where: str, entry, allowed_ids: set, errors: list, tag_rule: str) -> None:
    """`tag_rule`: `required` (blockers_and_risks), or `none` (every other section)."""
    if not isinstance(entry, dict):
        errors.append(f"{where}: an entry must be an object with text and items")
        return
    if not _is_text(entry.get("text")):
        errors.append(f"{where}: an entry needs non-empty text")
    items = entry.get("items")
    if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
        errors.append(f"{where}: items must be a list of item ids")
    else:
        for item_id in items:
            if item_id not in allowed_ids:
                errors.append(f"{where}: item id {item_id!r} is not in report-items.jsonl")
    link = entry.get("link")
    if link is not None and not _is_text(link):
        errors.append(f"{where}: link must be a string or null")
    tag = entry.get("tag")
    if tag_rule == "required":
        if tag not in TAGS:
            errors.append(f"{where}: tag must be 'blocker' or 'risk' in blockers_and_risks, got {tag!r}")
    elif tag is not None:
        errors.append(f"{where}: a tag ({tag!r}) is allowed only in blockers_and_risks")


def _check_period(period, errors: list) -> None:
    if not isinstance(period, dict):
        errors.append("period must be an object with start, end, and label")
        return
    for key in ("start", "end"):
        value = period.get(key)
        try:
            date.fromisoformat(value)
        except (TypeError, ValueError):
            errors.append(f"period.{key} must be a date (YYYY-MM-DD), got {value!r}")
    if not _is_text(period.get("label")):
        errors.append("period.label must be a non-empty string")


def validate_report(report, selection: dict, allowed_ids: set) -> list:
    """One message per problem; an empty list means the report may be rendered."""
    errors: list = []
    if not isinstance(report, dict):
        return ["the report must be a JSON object"]
    if report.get("version") != VERSION:
        errors.append(f"version must be {VERSION}, got {report.get('version')!r}")
    report_type = report.get("type")
    if report_type not in SECTIONS:
        errors.append(f"type must be one of {', '.join(SECTIONS)}, got {report_type!r}")
        report_type = None
    if "language" in report and not _is_text(report["language"]):
        errors.append("language must be a non-empty string")
    _check_period(report.get("period"), errors)

    levels = selection.get("levels") if isinstance(selection.get("levels"), dict) else {}
    clients = report.get("clients")
    if not isinstance(clients, list):
        errors.append("clients must be a list")
        clients = []
    seen = set()
    for index, entry in enumerate(clients):
        if not isinstance(entry, dict) or not _is_text(entry.get("client")):
            errors.append(f"clients[{index}] must be an object with a client name")
            continue
        name = entry["client"]
        where = f"client {name!r}"
        if name in seen:
            errors.append(f"{where} appears twice")
        seen.add(name)
        selected = levels.get(name)
        if name not in levels:
            errors.append(f"{where} is not in the selection (selected: {', '.join(levels) or 'none'})")
        level = entry.get("level")
        if level not in LEVELS:
            errors.append(f"{where}: level must be one of {', '.join(LEVELS)}, got {level!r}")
        elif selected is not None and level != selected:
            errors.append(f"{where}: level {level!r} differs from the selection's {selected!r}")
        hours_total = entry.get("hours_total")
        if hours_total is not None and (isinstance(hours_total, bool) or not isinstance(hours_total, (int, float))):
            errors.append(f"{where}: hours_total must be a number or null")
        sections = entry.get("sections")
        if not isinstance(sections, dict):
            errors.append(f"{where}: sections must be an object")
            continue
        # The selection's level limits the sections; a report cannot widen it by claiming another.
        effective = selected if selected in LEVELS else (level if level in LEVELS else None)
        for section, entries in sections.items():
            if report_type is None:
                continue
            if section not in SECTIONS[report_type]:
                errors.append(f"{where}: unknown section {section!r} for a {report_type}")
                continue
            if effective is not None and section not in LEVEL_SECTIONS[report_type][effective]:
                errors.append(f"{where}: section {section!r} is beyond the {effective!r} level")
                continue
            if not isinstance(entries, list):
                errors.append(f"{where}: section {section!r} must be a list of entries")
                continue
            rule = "required" if section == "blockers_and_risks" else "none"
            for number, item in enumerate(entries, 1):
                _check_entry(f"{where} {section} #{number}", item, allowed_ids, errors, rule)

    unassigned = report.get("unassigned")
    if unassigned:
        if selection.get("mode") != "combined":
            errors.append("unassigned entries are allowed only in a combined report")
        elif not isinstance(unassigned, list):
            errors.append("unassigned must be a list of entries")
        else:
            for number, item in enumerate(unassigned, 1):
                _check_entry(f"unassigned #{number}", item, allowed_ids, errors, "none")
    elif unassigned is not None and not isinstance(unassigned, list):
        errors.append("unassigned must be a list of entries")
    return errors


def _lines(entries, prefix: str) -> list:
    return [f"- {prefix}{entry['text']}" for entry in entries]


def field_values(report: dict, client_entry: dict | None) -> dict:
    """Section fields as `- text` lines, for targets and Markdown.

    With a client entry, its lines are plain. With `None`, the report's clients are merged; when
    there are several, each line starts with `[Client]` (the display name). A report-type report
    also gets `blockers` and `risks`, split from the tags of `blockers_and_risks`.
    """
    report_type = report.get("type", "report")
    names = list(SECTIONS.get(report_type, ()))
    if report_type == "report":
        names += ["blockers", "risks"]
    clients = report.get("clients") or []
    chosen = [client_entry] if client_entry is not None else clients
    prefixed = client_entry is None and len(chosen) > 1

    values = {}
    for name in names:
        lines: list = []
        for entry in chosen:
            sections = entry.get("sections") or {}
            if name in ("blockers", "risks") and report_type == "report":
                tag = name[:-1]
                entries = [e for e in sections.get("blockers_and_risks") or [] if e.get("tag") == tag]
            else:
                entries = sections.get(name) or []
            prefix = f"[{display_name(entry['client'])}] " if prefixed else ""
            lines.extend(_lines(entries, prefix))
        values[name] = "\n".join(lines)
    return values
