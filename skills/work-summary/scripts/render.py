#!/usr/bin/env python3
"""
render.py - turn a report file into the chat answer or a file.

    render.py chat --run DIR --report FILE
    render.py file --run DIR --report FILE --out OUT [--append | --overwrite] [--target NAME]

The report file is the JSON the agent writes. Both commands read
selection.json, report-items.jsonl, and sources.json from DIR (a timesheet report also reads
timesheet.json) and validate the report first: a report that cites an item id outside
report-items.jsonl, names a client outside the selection, or carries a section beyond its client's
level is refused, with every error listed.

chat prints the Markdown, headed by the source states. file writes it to OUT and prints
`OK: wrote <path>`. OUT is a path or a bare type (md, xlsx, csv). A path gets a timestamp prefix
(`D:\\out\\ts.md` -> `D:\\out\\20261212143005-ts.md`); a bare type writes
`<output_dir>/<timestamp>-<report>-<audience or client>.<ext>`. --append and --overwrite use the
path exactly. For a `.md`, the file holds the same text as chat, and --append adds a blank line and
the text.

A `.xlsx` has one sheet per client (plus `Summary` in a combined report, `Unassigned` when present) and,
for a timesheet, a totals row on each sheet. A `.csv` is one flat file (UTF-8 with a BOM, no totals row).
Reports and standups use `date, client, section, item, source, link`; a timesheet uses `date, client,
project, task, proposed_hours, basis, final_hours`. --append adds rows to the `.csv` (its header must
match) or to the matching sheet of the `.xlsx` (created when missing); --overwrite replaces the file.
Before --append or --overwrite changes an `.xlsx`, it is copied to `<name>.bak-<timestamp>.xlsx`, and a
WARNING goes to stderr when it holds charts, images, or pivot tables that may not survive the write. A
file open in Excel or read-only is an error (exit 1) that leaves it untouched. --target NAME gives the
saved layout from the config (`config.py target ...`) instead of the flat rows; for an `.xlsx` it uses the
target's `sheet` and `header_row`.
Exit: 0 success, 1 runtime error (including an invalid report), 2 usage error.
"""

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.cli import ArgParser, RuntimeFailure, UsageError, run_main  # noqa: E402
from ws.fsutil import write_text_atomic  # noqa: E402
from ws.items import read_items  # noqa: E402
from ws.output import is_bare_type, output_format, resolve_output  # noqa: E402
from ws.render_md import report_to_markdown  # noqa: E402
from ws.render_table import (  # noqa: E402
    FLAT_HEADERS, TIMESHEET_HEADERS, backup, flat_rows, report_rows, risky_features, timesheet_rows, write_csv,
    write_xlsx)
from ws.report import load_report, timesheet_rows_for, validate_report  # noqa: E402
from ws.targets import target_rows  # noqa: E402

SELECTION_FILE = "selection.json"
ITEMS_FILE = "report-items.jsonl"
SOURCES_FILE = "sources.json"
TIMESHEET_FILE = "timesheet.json"


def build_parser() -> ArgParser:
    ap = ArgParser(prog="render.py", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True, metavar="<command>")
    chat = sub.add_parser("chat", help="print the report as Markdown")
    chat.add_argument("--run", required=True, help="the run folder")
    chat.add_argument("--report", required=True, help="the report file")
    file = sub.add_parser("file", help="write the report to a file")
    file.add_argument("--run", required=True, help="the run folder")
    file.add_argument("--report", required=True, help="the report file")
    file.add_argument("--out", required=True, help="a path, or a bare type: md, xlsx, csv")
    mode = file.add_mutually_exclusive_group()
    mode.add_argument("--append", action="store_true", help="add to the existing file at --out")
    mode.add_argument("--overwrite", action="store_true", help="replace the file at --out")
    file.add_argument("--target", help="a saved layout from the config")
    return ap


PRODUCERS = {
    SELECTION_FILE: "assign.py", ITEMS_FILE: "assign.py", SOURCES_FILE: "collect.py",
    TIMESHEET_FILE: "timesheet.py confirm",
}


def producer_hint(path: Path) -> str:
    return f"run {PRODUCERS[path.name]} first" if path.name in PRODUCERS else "check the path"


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeFailure(f"cannot read {path}: {exc}; {producer_hint(path)}") from exc
    except ValueError as exc:
        raise RuntimeFailure(f"{path} is not valid JSON: {exc}") from exc


def read_list_of_objects(path: Path) -> list:
    data = read_json(path)
    if not isinstance(data, list) or not all(isinstance(entry, dict) for entry in data):
        raise RuntimeFailure(f"{path} must be a JSON list of objects")
    return data


def read_run_items(path: Path) -> dict:
    """item id -> Item, from report-items.jsonl."""
    if not path.is_file():
        raise RuntimeFailure(f"cannot read {path}: no such file; {producer_hint(path)}")
    return {item.id: item for item in read_items(path)}


def read_owners(path: Path) -> dict:
    """item id -> client (None when the item has no client), from report-items.jsonl."""
    return {item_id: item.client for item_id, item in read_run_items(path).items()}


class Loaded(NamedTuple):
    report: dict
    selection: dict
    text: str
    timesheet: list | None   # timesheet.json rows, for a timesheet report
    items: dict              # item id -> Item, from report-items.jsonl


def load_run(run: Path, report: dict) -> tuple:
    """(selection, states, timesheet rows or None, items by id)."""
    selection = read_json(run / SELECTION_FILE)
    if not isinstance(selection, dict):
        raise RuntimeFailure(f"{run / SELECTION_FILE} must be a JSON object")
    states = read_list_of_objects(run / SOURCES_FILE)
    items = read_run_items(run / ITEMS_FILE)
    rows = read_list_of_objects(run / TIMESHEET_FILE) if report.get("type") == "timesheet" else None
    return selection, states, rows, items


def visible_states(states: list, selection: dict) -> list:
    """The source states a report may show: only the selection's clients, except in combined mode."""
    if selection.get("mode") == "combined":
        return states
    levels = selection.get("levels") or {}
    return [s for s in states if s.get("client") in levels]


def load_and_validate(a) -> Loaded:
    run = Path(a.run)
    if not run.is_dir():
        raise RuntimeFailure(f"{run} is not a folder")
    report = load_report(a.report)
    selection, states, rows, items = load_run(run, report)
    owners = {item_id: item.client for item_id, item in items.items()}
    errors = validate_report(report, selection, owners)
    if errors:
        listed = "\n".join(f"  - {e}" for e in errors)
        raise RuntimeFailure(f"the report is invalid ({len(errors)} problem{'s' if len(errors) != 1 else ''}):\n{listed}")
    text = report_to_markdown(report, visible_states(states, selection), rows)
    return Loaded(report, selection, text, rows, items)


def cmd_chat(a) -> int:
    sys.stdout.write(load_and_validate(a).text)
    return 0


def who_for(selection: dict) -> str:
    if selection.get("mode") == "combined":
        return "combined"
    return selection.get("name") or "combined"


def named_target(name: str, cfg: dict) -> dict:
    targets = cfg.get("targets") or {}
    if name not in targets:
        known = ", ".join(sorted(targets)) or "none"
        raise UsageError(f"no target named {name!r} in the config (known: {known}); see config.py target list")
    return targets[name]


DEFAULT_SHEETS = {"report": "Report", "standup": "Standup", "timesheet": "Timesheet"}


def build_tables(loaded: Loaded, extension: str, target: dict | None, cfg: dict) -> tuple:
    """(sheets, headers, rows): `sheets` (name -> (headers, rows)) for an `.xlsx`, `headers` and `rows`
    for a `.csv`. Timesheet rows pass through `timesheet_rows_for` first, so a summary or hours client
    gets only its `Total` rows."""
    report, selection = loaded.report, loaded.selection
    report_type = report.get("type", "report")
    combined = selection.get("mode") == "combined"
    filtered = None
    if report_type == "timesheet":
        levels = {c["client"]: c["level"] for c in report.get("clients") or []}
        filtered = timesheet_rows_for(loaded.timesheet or [], levels)
    if target is not None:
        headers, rows = target_rows(target, report, cfg, loaded.items, timesheet_rows=filtered)
        sheet = target.get("sheet") or DEFAULT_SHEETS.get(report_type, "Report")
        return {sheet: (headers, rows)}, headers, rows
    if filtered is not None:
        headers = TIMESHEET_HEADERS
        sheets = timesheet_rows(filtered, totals=True, combined=combined)
        rows = flat_rows(timesheet_rows(filtered, totals=False, combined=combined))
    else:
        headers = FLAT_HEADERS
        sheets = report_rows(report, loaded.items, combined=combined)
        rows = flat_rows(sheets)
    named = {name: (headers, sheet_rows) for name, sheet_rows in sheets.items()}
    return named or {DEFAULT_SHEETS.get(report_type, "Report"): (headers, [])}, headers, rows


def cmd_file(a) -> int:
    extension = output_format(a.out)
    if a.target and extension == "md":
        raise UsageError("targets need .xlsx or .csv")
    loaded = load_and_validate(a)
    cfg = wsconfig.load_config() if (a.target or is_bare_type(a.out)) else {}
    tables = target = None
    if extension != "md":
        target = named_target(a.target, cfg) if a.target else None
        tables = build_tables(loaded, extension, target, cfg)
    output_dir = Path.cwd()
    if is_bare_type(a.out):
        configured = cfg.get("settings", {}).get("output_dir")
        output_dir = Path(configured) if configured else output_dir
    now = datetime.now()
    path = resolve_output(a.out, output_dir=output_dir, report_type=loaded.report["type"],
                          who=who_for(loaded.selection), now=now, append=a.append, overwrite=a.overwrite)
    if extension == "md":
        text = loaded.text
        if a.append:
            try:
                existing = path.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise RuntimeFailure(f"cannot read {path}: {exc}") from exc
            if existing:
                text = existing.rstrip("\r\n") + "\n\n" + text
        write_text_atomic(path, text, what=str(path))
    else:
        sheets, headers, rows = tables
        if extension == "csv":
            write_csv(path, headers, rows, append=a.append)
        else:
            if (a.append or a.overwrite) and path.exists():
                saved = backup(path, now)
                risky = risky_features(path)
                if risky:
                    print(f"WARNING: {path} has {', '.join(risky)}; they may not survive this write. "
                          f"Backup: {saved}", file=sys.stderr)
            header_row = target["header_row"] if a.target else 1
            write_xlsx(path, sheets, append=a.append, header_row=header_row)
    print(f"OK: wrote {path}")
    return 0


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    return cmd_chat(a) if a.command == "chat" else cmd_file(a)


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
