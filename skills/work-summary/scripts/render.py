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
the text. `.xlsx`, `.csv`, and --target come with a later release.
Exit: 0 success, 1 runtime error (including an invalid report), 2 usage error.
"""

import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.cli import ArgParser, RuntimeFailure, UsageError, run_main  # noqa: E402
from ws.fsutil import write_text_atomic  # noqa: E402
from ws.items import read_items  # noqa: E402
from ws.output import is_bare_type, output_format, resolve_output  # noqa: E402
from ws.render_md import report_to_markdown  # noqa: E402
from ws.report import load_report, validate_report  # noqa: E402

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


def read_owners(path: Path) -> dict:
    """item id -> client (None when the item has no client), from report-items.jsonl."""
    if not path.is_file():
        raise RuntimeFailure(f"cannot read {path}: no such file; {producer_hint(path)}")
    return {item.id: item.client for item in read_items(path)}


def load_run(run: Path, report: dict) -> tuple:
    """(selection, states, timesheet rows or None, item owners)."""
    selection = read_json(run / SELECTION_FILE)
    if not isinstance(selection, dict):
        raise RuntimeFailure(f"{run / SELECTION_FILE} must be a JSON object")
    states = read_list_of_objects(run / SOURCES_FILE)
    owners = read_owners(run / ITEMS_FILE)
    rows = read_list_of_objects(run / TIMESHEET_FILE) if report.get("type") == "timesheet" else None
    return selection, states, rows, owners


def visible_states(states: list, selection: dict) -> list:
    """The source states a report may show: only the selection's clients, except in combined mode."""
    if selection.get("mode") == "combined":
        return states
    levels = selection.get("levels") or {}
    return [s for s in states if s.get("client") in levels]


def load_and_validate(a) -> tuple:
    """(report, selection, markdown text)."""
    run = Path(a.run)
    if not run.is_dir():
        raise RuntimeFailure(f"{run} is not a folder")
    report = load_report(a.report)
    selection, states, rows, owners = load_run(run, report)
    errors = validate_report(report, selection, owners)
    if errors:
        listed = "\n".join(f"  - {e}" for e in errors)
        raise RuntimeFailure(f"the report is invalid ({len(errors)} problem{'s' if len(errors) != 1 else ''}):\n{listed}")
    return report, selection, report_to_markdown(report, visible_states(states, selection), rows)


def cmd_chat(a) -> int:
    _, _, text = load_and_validate(a)
    sys.stdout.write(text)
    return 0


def who_for(selection: dict) -> str:
    if selection.get("mode") == "combined":
        return "combined"
    return selection.get("name") or "combined"


def cmd_file(a) -> int:
    if a.target:
        raise UsageError("targets need .xlsx or .csv")
    extension = output_format(a.out)
    if extension != "md":
        raise UsageError(f".{extension} output is not supported yet")
    report, selection, text = load_and_validate(a)
    output_dir = Path.cwd()
    if is_bare_type(a.out):
        configured = wsconfig.load_config().get("settings", {}).get("output_dir")
        output_dir = Path(configured) if configured else output_dir
    path = resolve_output(a.out, output_dir=output_dir, report_type=report["type"], who=who_for(selection),
                          now=datetime.now(), append=a.append, overwrite=a.overwrite)
    if a.append:
        try:
            existing = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RuntimeFailure(f"cannot read {path}: {exc}") from exc
        if existing:
            text = existing.rstrip("\r\n") + "\n\n" + text
    write_text_atomic(path, text, what=str(path))
    print(f"OK: wrote {path}")
    return 0


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    return cmd_chat(a) if a.command == "chat" else cmd_file(a)


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
