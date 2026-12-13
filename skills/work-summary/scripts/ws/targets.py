"""Target layouts: a saved set of columns, each a template over the report's fields.

`target_rows` turns a validated report (and, for a timesheet, its already filtered rows) into the
header names and rows of one target. Templates use `{name}`, `{me.name}`, and `{date_field:<strftime>}`;
`%-d` and `%-m` give no leading zero on every OS, and `%b %B %a %A` are English whatever the
machine's locale, because the strftime of the platform is never asked for them.
"""

import re
from datetime import date

from ws.cli import RuntimeFailure, UsageError
from ws.period import week_monday
from ws.entries import entry_date, entry_link, entry_sources
from ws.report import LEVEL_SECTIONS, NEXT_STEPS_REPLACED, SECTIONS, display_name, field_values

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

REPORT_FIELDS = ("me.name", "client", "period_start", "period_end", "week_monday", "hours_total")
ENTRY_FIELDS = ("text", "link", "tag", "date", "source")
TIMESHEET_FIELDS = ("date", "project", "task", "hours", "basis")
BLOCKER_FIELDS = ("blockers", "risks")

_TOKEN = re.compile(r"\{\{|\}\}|\{([^{}]*)\}")
_WHOLE = re.compile(r"\{([^{}:]+)\}")


def _strftime(value: date, spec: str) -> str:
    """`strftime` with `%-d`, `%-m`, and English `%b %B %a %A` handled here, from fixed tables."""
    out = []
    i = 0
    while i < len(spec):
        ch = spec[i]
        if ch != "%" or i + 1 >= len(spec):
            out.append(ch)
            i += 1
            continue
        code = spec[i + 1]
        if code == "-" and i + 2 < len(spec) and spec[i + 2] in "dm":
            out.append(str(value.day if spec[i + 2] == "d" else value.month))
            i += 3
            continue
        names = {"b": MONTHS[value.month - 1][:3], "B": MONTHS[value.month - 1],
                 "a": DAYS[value.weekday()][:3], "A": DAYS[value.weekday()]}
        out.append(names[code] if code in names else "%" + code)
        i += 2
    try:
        return value.strftime("".join(out))
    except ValueError as exc:
        raise UsageError(f"cannot format a date with {spec!r}: {exc}") from exc


def _format_value(name: str, value, spec: str) -> str:
    if value is None:
        return ""
    if isinstance(value, date):
        return _strftime(value, spec) if spec else value.isoformat()
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        try:
            return format(value, spec) if spec else f"{round(float(value), 2):g}"
        except ValueError as exc:
            raise UsageError(f"cannot format {name!r} with {spec!r}: {exc}") from exc
    if spec:
        raise UsageError(f"field {name!r} is text and takes no format (got {spec!r})")
    return str(value)


def _lookup(name: str, fields: dict):
    if name not in fields:
        raise UsageError(f"unknown field {{{name}}}; available: {', '.join(sorted(fields)) or 'none'}")
    return fields[name]


def format_template(template: str, fields: dict) -> str:
    """Fill `{name}` and `{name:spec}`; `{{` and `}}` are literal braces. An unknown field is a UsageError."""

    def replace(match):
        token = match.group(0)
        if token == "{{":
            return "{"
        if token == "}}":
            return "}"
        name, _, spec = match.group(1).partition(":")
        name = name.strip()
        return _format_value(name, _lookup(name, fields), spec)

    return _TOKEN.sub(replace, template)


def _placeholders(template: str) -> list:
    return [m.group(1).partition(":")[0].strip() for m in _TOKEN.finditer(template) if m.group(1) is not None]


def _cell(template: str, fields: dict):
    """A template's value; a lone `{number}` stays a number so a sheet can sum it."""
    whole = _WHOLE.fullmatch(template)
    if whole is not None:
        value = _lookup(whole.group(1).strip(), fields)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return round(value, 4)
    return format_template(template, fields).strip("\n")


def _iso(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return value


def _base_fields(report: dict, cfg: dict) -> dict:
    start = date.fromisoformat(report["period"]["start"])
    return {"me.name": ((cfg.get("me") or {}).get("name") or ""), "period_start": start,
            "period_end": date.fromisoformat(report["period"]["end"]), "week_monday": week_monday(start)}


def _hours(rows: list) -> float:
    return round(sum(float(r["final_hours"]) for r in rows), 4)


def _available(target: dict, report: dict) -> set:
    report_type = report.get("type", "report")
    names = set(REPORT_FIELDS)
    if target.get("row_per") == "item":
        if report_type == "timesheet":
            return names | set(TIMESHEET_FIELDS)
        return names | set(ENTRY_FIELDS)
    names |= set(SECTIONS.get(report_type, ()))
    if report_type == "report":
        names |= set(BLOCKER_FIELDS)
    return names


def _check_templates(target: dict, report: dict) -> None:
    available = _available(target, report)
    for column, template in (target.get("columns") or {}).items():
        for name in _placeholders(template):
            if name == "next_steps":
                raise UsageError(f"target column {column!r}: {NEXT_STEPS_REPLACED}")
            if name not in available:
                raise UsageError(f"target column {column!r} uses unknown field {{{name}}}; "
                                 f"available: {', '.join(sorted(available))}")


def _section_entries(report_type: str, client: dict, section: str) -> list:
    """The entries of one section of a client, or none when the client's level excludes it."""
    base, tag = section, None
    if report_type == "report" and section in BLOCKER_FIELDS:
        base, tag = "blockers_and_risks", section[:-1]
    level = client.get("level") or "full"
    if base not in LEVEL_SECTIONS[report_type].get(level, ()):
        return []
    entries = (client.get("sections") or {}).get(base) or []
    return [e for e in entries if tag is None or e.get("tag") == tag]


def target_rows(target: dict, report: dict, cfg: dict, items_by_id: dict,
                timesheet_rows: list | None = None, zones: dict | None = None) -> tuple:
    """`(headers, rows)` for one target. `timesheet_rows` (filtered by `timesheet_rows_for`) is
    required for a timesheet report. `zones` maps client -> ZoneInfo for entry dates. A number-only
    template gives a number cell; the rest are text.

    `row_per`: `report` is one row, merged for several clients; `client` is one row per client;
    `item` is one row per entry of the target's `section` (per timesheet row for a timesheet).
    """
    columns = target.get("columns") or {}
    row_per = target.get("row_per") or "report"
    report_type = report.get("type", "report")
    _check_templates({**target, "row_per": row_per}, report)
    base = _base_fields(report, cfg)
    clients = report.get("clients") or []
    headers = list(columns)

    def make(fields: dict) -> list:
        return [_cell(template, fields) for template in columns.values()]

    if report_type == "timesheet":
        if timesheet_rows is None:
            raise RuntimeFailure("a timesheet target needs the timesheet rows; run timesheet.py confirm first")
        by_client: dict = {}
        for row in timesheet_rows:
            by_client.setdefault(row["client"], []).append(row)
        if row_per == "item":
            rows = [make({**base, "client": display_name(r["client"]), "date": _iso(r.get("date")),
                          "project": r.get("project") or "", "task": r.get("task") or "",
                          "hours": r["final_hours"], "basis": r.get("basis") or "",
                          "hours_total": _hours(by_client[r["client"]])}) for r in timesheet_rows]
        elif row_per == "client":
            rows = [make({**base, "client": display_name(c["client"]),
                          "hours_total": _hours(by_client.get(c["client"], []))}) for c in clients]
        else:
            rows = [make({**base, "client": ", ".join(display_name(c["client"]) for c in clients),
                          "hours_total": _hours(timesheet_rows)})]
        return headers, rows

    if row_per == "item":
        section = target.get("section")
        if section == "next_steps":
            raise UsageError(f"target section {section!r}: {NEXT_STEPS_REPLACED}")
        if section not in SECTIONS[report_type] and not (report_type == "report" and section in BLOCKER_FIELDS):
            raise UsageError(f"unknown section {section!r} for a {report_type}; use "
                             f"{', '.join(SECTIONS[report_type] + (BLOCKER_FIELDS if report_type == 'report' else ()))}")
        start = report["period"]["start"]
        rows = []
        for client in clients:
            for entry in _section_entries(report_type, client, section):
                rows.append(make({**base, "client": display_name(client["client"]),
                                  "hours_total": client.get("hours_total") or 0, "text": entry["text"],
                                  "link": entry_link(entry, items_by_id), "tag": entry.get("tag") or "",
                                  "date": _iso(entry_date(entry, items_by_id, start,
                                                          (zones or {}).get(client["client"]))),
                                  "source": ", ".join(entry_sources(entry, items_by_id))}))
        return headers, rows

    if row_per == "client":
        rows = [make({**base, **field_values(report, c), "client": display_name(c["client"]),
                      "hours_total": c.get("hours_total") or 0}) for c in clients]
        return headers, rows
    total = round(sum(float(c.get("hours_total") or 0) for c in clients), 4)
    return headers, [make({**base, **field_values(report, None),
                           "client": ", ".join(display_name(c["client"]) for c in clients), "hours_total": total})]
