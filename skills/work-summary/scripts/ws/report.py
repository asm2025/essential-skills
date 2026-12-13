"""The report file the agent writes, its validation, and the field values targets and Markdown use.

`validate_report` is the second half of the privacy gate (after `assign.py`): a report may cite only
item ids that `report-items.jsonl` holds, name only the clients of the selection, and carry only the
sections its level allows. A `summary` client's `focus` entry must also cite at least one item, so the
gate can check that it rests on that client's own items (a `full` client's uncited entry is only a
warning). Every problem is listed, never just the first.
"""

import json
from collections.abc import Mapping
from datetime import date
from pathlib import Path

from ws.cli import RuntimeFailure

VERSION = 1
TAGS = ("blocker", "risk")
NEXT_STEPS_REPLACED = "next_steps was replaced by action_items and focus"

SECTIONS = {
    "report": ("highlights", "progress", "meetings", "blockers_and_risks", "requests", "action_items", "focus"),
    "standup": ("done", "today", "blockers"),
    "timesheet": (),
}

LEVEL_SECTIONS = {
    "report": {"full": SECTIONS["report"], "summary": ("highlights", "progress", "focus"), "hours": ()},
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


def _check_entry(where: str, entry, allowed_ids, errors: list, tagged: bool, owner: str | None) -> None:
    """Check one entry. `tagged` is true in blockers_and_risks (a tag is required there, forbidden elsewhere).

    `owner` is the client the entry sits under (None for an unassigned entry). When `allowed_ids`
    maps item id -> client, an entry may cite only items of its owner; a plain set only checks
    membership.
    """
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
            elif isinstance(allowed_ids, Mapping) and (allowed_ids[item_id] or None) != owner:
                if owner is None:
                    why = "belongs to a client, but an unassigned entry may cite only items with no client"
                elif allowed_ids[item_id]:
                    why = "belongs to another client"
                else:
                    why = "has no client, so only an unassigned entry may cite it"
                errors.append(f"{where}: item id {item_id!r} {why}")
    link = entry.get("link")
    if link is not None and not _is_text(link):
        errors.append(f"{where}: link must be a string or null")
    tag = entry.get("tag")
    if tagged:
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


def validate_report(report, selection: dict, allowed_ids) -> list:
    """One message per problem; an empty list means the report may be rendered.

    `allowed_ids` is a mapping item id -> client (None for an item with no client), as built from
    `report-items.jsonl`, or a plain set of ids (membership only).
    """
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
        if report_type in ("report", "standup") and (selected or level) == "hours" and hours_total is None:
            errors.append(f"{where}: an hours-level client needs a numeric hours_total")
        # The selection's level limits the sections; a report cannot widen it by claiming another.
        effective = selected if selected in LEVELS else (level if level in LEVELS else None)
        for section, entries in sections.items():
            if report_type is None:
                continue
            if section == "next_steps" and report_type == "report":
                errors.append(f"{where}: {NEXT_STEPS_REPLACED}")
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
            for number, item in enumerate(entries, 1):
                _check_entry(f"{where} {section} #{number}", item, allowed_ids, errors,
                             section == "blockers_and_risks", name)
                if (effective == "summary" and section == "focus" and isinstance(item, dict)
                        and item.get("items") == []):
                    errors.append(f"{where} focus #{number}: a summary-level focus entry must cite at least one item")

    unassigned = report.get("unassigned")
    if unassigned:
        if selection.get("mode") != "combined":
            errors.append("unassigned entries are allowed only in a combined report")
        elif not isinstance(unassigned, list):
            errors.append("unassigned must be a list of entries")
        else:
            for number, item in enumerate(unassigned, 1):
                _check_entry(f"unassigned #{number}", item, allowed_ids, errors, False, None)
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


UNCITED_TEXT_LIMIT = 60


def uncited_entries(report: dict) -> list:
    """`(client, section, text)` of every entry with no item ids, text cut to 60 characters.

    The gate cannot check what an entry rests on when it cites nothing, so `render.py` warns the
    owner about each one (an hours comparison legitimately cites nothing). An unassigned entry has
    the client `Unassigned` and no section.
    """
    found = []
    for client in report.get("clients") or []:
        for section, entries in (client.get("sections") or {}).items():
            for entry in entries or []:
                if isinstance(entry, dict) and not entry.get("items"):
                    found.append((str(client.get("client")), section, str(entry.get("text") or "")[:UNCITED_TEXT_LIMIT]))
    for entry in report.get("unassigned") or []:
        if isinstance(entry, dict) and not entry.get("items"):
            found.append(("Unassigned", "", str(entry.get("text") or "")[:UNCITED_TEXT_LIMIT]))
    return found


def final_hours(row: dict) -> float:
    """A timesheet row's confirmed hours; a row not confirmed yet is a RuntimeFailure."""
    hours = row.get("final_hours")
    if isinstance(hours, bool) or not isinstance(hours, (int, float)):
        raise RuntimeFailure("timesheet.json has a row without final_hours; run timesheet.py confirm first")
    return hours


def _check_rows(rows: list) -> None:
    """Every row must have the shape the code below reads; a wrong one is a clean error, not a crash."""
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise RuntimeFailure(f"timesheet.json row {number} is not an object")
        if not _is_text(row.get("client")):
            raise RuntimeFailure(f"timesheet.json row {number} has no client name")
        if not _is_text(row.get("date")):
            raise RuntimeFailure(f"timesheet.json row {number} has no date")
        proposed = row.get("proposed_hours")
        if proposed is not None and (isinstance(proposed, bool) or not isinstance(proposed, (int, float))):
            raise RuntimeFailure(f"timesheet.json row {number} has proposed_hours {proposed!r}, not a number")
        final_hours(row)


def timesheet_rows_for(rows: list, levels: dict) -> list:
    """The timesheet rows a report may show, by client level (`levels` maps client -> level).

    A `full` client keeps its rows. A `summary` or `hours` client gets one row per day with the task
    `Total`, no project, no basis, and the day's summed final hours: meeting titles and email counts
    are the detail those levels exclude. A row of a client outside `levels` is refused, and so is a
    row of the wrong shape (a RuntimeFailure that names its number). A row with 0 final hours (a dropped
    row) is left out, and so is a `Total` row that would hold 0.
    """
    _check_rows(rows)
    outside = sorted({str(r.get("client")) for r in rows if r.get("client") not in levels})
    if outside:
        raise RuntimeFailure(
            f"timesheet.json has rows for clients not in the report: {', '.join(outside)}")
    out: list = []
    totals: dict = {}
    for row in rows:
        hours = final_hours(row)
        if hours == 0:
            continue
        client = row["client"]
        if levels[client] == "full":
            out.append(row)
            continue
        key = (client, row.get("date"))
        if key not in totals:
            totals[key] = {"date": row.get("date"), "client": client, "project": "", "task": "Total",
                           "task_key": "", "proposed_hours": 0.0, "final_hours": 0.0, "basis": "",
                           "items": [], "confirmed_at": None}
            out.append(totals[key])
        totals[key]["proposed_hours"] += float(row.get("proposed_hours") or 0)
        totals[key]["final_hours"] += float(hours)
    for total in totals.values():
        total["proposed_hours"] = round(total["proposed_hours"], 4)
        total["final_hours"] = round(total["final_hours"], 4)
    return out
