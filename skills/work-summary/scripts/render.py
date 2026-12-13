#!/usr/bin/env python3
"""
render.py - turn a report file into the chat answer or a file.

    render.py chat --run DIR --report FILE
    render.py file --run DIR --report FILE --out OUT [--append | --overwrite] [--target NAME]
    render.py draft --run DIR --report FILE --html FILE [--mailbox NAME] [--to ADDRS] [--cc ADDRS] [--subject TEXT]

The report file is the JSON the agent writes. Every command reads
selection.json, report-items.jsonl, and sources.json from DIR (a timesheet report also reads
timesheet.json) and validate the report first: a report that cites an item id outside
report-items.jsonl, names a client outside the selection, or carries a section beyond its client's
level is refused, with every error listed. A `summary` client's `focus` entry that cites no item is
refused too. The Markdown heading of the `focus` section reads `Focus for <label>`, the label being the
client's `ahead_label` in run.json (just `Focus` when the run folder has none).

chat prints the Markdown, headed by the source states. file writes it to OUT and prints
`OK: wrote <path>`. OUT is a path or a bare type (md, html, xlsx, csv). A path gets a timestamp prefix
(`D:\\out\\ts.md` -> `D:\\out\\20261212143005-ts.md`); a bare type writes
`<output_dir>/<timestamp>-<report>-<audience or client>.<ext>`. --append and --overwrite use the
path exactly. For a `.md`, the file holds the same text as chat, and --append adds a blank line and
the text.

An `.html` is the report as an email body for the owner to review: a complete UTF-8 HTML document with
no `Sources:` line. Raw HTML and images in entries are shown as text (entry text comes from other
people), so no tag or image is made from it, only http, https, and mailto links are made, and an entry's link
that is not one of those (a transcript's `file:` path) is left out. After the OK line it prints
`SUBJECT: <subject>`, the draft's default subject (not for a combined report, which gets no draft).
Only --overwrite applies: --append and --target are a usage error (exit 2). It needs three packages from requirements.txt that `.md`, `.xlsx`,
and `.csv` do not (markdown-it-py, mdit-py-plugins, linkify-it-py): without them it exits 1.

A `.xlsx` has one sheet per client (plus `Summary` in a combined report, `Unassigned` when present) and,
for a timesheet, a totals row on each sheet. A `.csv` is one flat file (UTF-8 with a BOM, no totals row);
text that could start a spreadsheet formula is neutralized (`- ` bullets become `\u2022 `, other `=+-@` starts get a
leading `'`). Entry dates are those of the earliest item in the client's time zone (from run.json).
Reports and standups use `date, client, section, item, source, link`; a timesheet uses `date, client,
project, task, proposed_hours, basis, final_hours`. --append adds rows to the `.csv` (its header must
match) or to the matching sheet of the `.xlsx` (created when missing); --overwrite replaces the file.
Before --append or --overwrite changes an `.xlsx`, it is copied to `<name>.bak-<timestamp>.xlsx`, and a
WARNING goes to stderr when it holds charts, images, pivot tables, or tables that may not survive the write. A
file open in Excel or read-only is an error (exit 1) that leaves it untouched. --target NAME gives the
saved layout from the config (`config.py target ...`) instead of the flat rows; for an `.xlsx` it uses the
target's `sheet` and `header_row` (a `.csv` target needs header_row 1).
draft saves the report as a draft email in classic Outlook (Windows) and prints
`OK: saved a draft in <address> Drafts: <subject>`. It never sends: the draft stays open for the owner to
review and send. --html is the `.html` the owner reviewed (`file --out ... .html`); the draft is made only
when it still matches the report file (line endings, a leading BOM, and whitespace at the end of the file
may differ, as an editor leaves them), else it exits 1 with `the report changed since <html> was written;
render the .html again and review it` (also exit 1 when --html cannot be read or is not UTF-8). The draft goes in the Drafts folder of one Outlook account, chosen
in this order: --mailbox (a mailbox name from the config, any client), the audience's `draft_mailbox`, the
one classic Outlook mailbox address of the single client the selection covers (an audience's clients, or
the client), else exit 2 with the candidates listed. A combined report gets no draft (exit 2). --to and --cc take addresses separated by
commas or semicolons; --subject replaces `<Weekly report | Monthly report | Report | Standup | Timesheet>:
<clients> \u2014 <period label>`. Outlook puts its signature for that account below the report. It needs the
packages `.html` needs.
Exit: 0 success, 1 runtime error (including an invalid report, a changed report, and an Outlook that is
missing or refuses), 2 usage error.
"""

import importlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.cli import ArgParser, RuntimeFailure, UsageError, run_main  # noqa: E402
from ws.draft import save_draft  # noqa: E402
from ws.fsutil import replace_via_temp  # noqa: E402
from ws.items import read_items  # noqa: E402
from ws.output import is_bare_type, output_format, resolve_output  # noqa: E402
from ws.render_md import report_to_markdown  # noqa: E402
from ws.render_table import (  # noqa: E402
    FLAT_HEADERS, TIMESHEET_HEADERS, backup, check_append, flat_rows, report_rows, risky_features, timesheet_rows,
    write_csv, write_xlsx)
from ws.report import load_report, timesheet_rows_for, uncited_entries, validate_report  # noqa: E402
from ws.targets import target_rows  # noqa: E402

SELECTION_FILE = "selection.json"
ITEMS_FILE = "report-items.jsonl"
SOURCES_FILE = "sources.json"
TIMESHEET_FILE = "timesheet.json"
RUN_FILE = "run.json"


def build_parser() -> ArgParser:
    ap = ArgParser(prog="render.py", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True, metavar="<command>")
    chat = sub.add_parser("chat", help="print the report as Markdown")
    chat.add_argument("--run", required=True, help="the run folder")
    chat.add_argument("--report", required=True, help="the report file")
    file = sub.add_parser("file", help="write the report to a file")
    file.add_argument("--run", required=True, help="the run folder")
    file.add_argument("--report", required=True, help="the report file")
    file.add_argument("--out", required=True, help="a path, or a bare type: md, html, xlsx, csv")
    mode = file.add_mutually_exclusive_group()
    mode.add_argument("--append", action="store_true", help="add to the existing file at --out")
    mode.add_argument("--overwrite", action="store_true", help="replace the file at --out")
    file.add_argument("--target", help="a saved layout from the config")
    draft = sub.add_parser("draft", help="save the report as a draft email in classic Outlook")
    draft.add_argument("--run", required=True, help="the run folder")
    draft.add_argument("--report", required=True, help="the report file")
    draft.add_argument("--html", required=True, help="the .html file the owner reviewed (render.py file --out)")
    draft.add_argument("--mailbox", help="the mailbox (config name) to create the draft in")
    draft.add_argument("--to", help="recipients, separated by commas or semicolons")
    draft.add_argument("--cc", help="cc recipients, separated by commas or semicolons")
    draft.add_argument("--subject", help="the subject (default: kind, clients, and period)")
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


class Loaded(NamedTuple):
    report: dict
    selection: dict
    text: str
    timesheet: list | None   # timesheet.json rows, for a timesheet report
    items: dict              # item id -> Item, from report-items.jsonl
    email_markdown: str      # the report Markdown for the `.html` email body: no `Sources:` line, no `file:` links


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
    for client, section, text in uncited_entries(report):
        where = f"{client} / {section}" if section else client
        print(f"WARNING: {where}: \"{text}\" cites no items; check it against report-items.jsonl before sharing",
              file=sys.stderr)
    shown, labels = visible_states(states, selection), read_ahead_labels(run)
    text = report_to_markdown(report, shown, rows, labels)
    email_markdown = report_to_markdown(report, shown, rows, labels, for_email=True)
    return Loaded(report, selection, text, rows, items, email_markdown)


REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements.txt"


def load_email():
    """`ws.report_email`, imported on first use so `chat`, `.md`, `.xlsx`, and `.csv` work without the
    packages `ws.mdhtml` needs (it names a missing one in the ImportError's `package`)."""
    try:
        email = importlib.import_module("ws.report_email")
    except ImportError as exc:
        package = getattr(exc, "package", None)
        hint = f"Run: python -m pip install -r {REQUIREMENTS}"
        if package is None:  # not one of the three packages: say what failed, in one line
            raise RuntimeFailure(f"cannot load the email module ({' '.join(str(exc).split())}). {hint}") from exc
        raise RuntimeFailure(f"{package} is not installed. {hint}") from exc
    return email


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


def _run_clients(run: Path) -> dict:
    """The `clients` object of run.json; empty when there is no run.json or it holds none."""
    if not (run / RUN_FILE).is_file():
        return {}
    meta = read_json(run / RUN_FILE)
    clients = meta.get("clients") if isinstance(meta, dict) else None
    return clients or {}


def read_ahead_labels(run: Path) -> dict:
    """client -> the label of the period ahead (`the week of Dec 14`), from run.json. A run folder
    collected before the label existed, or with no run.json, gives no label: the focus heading is then
    just `Focus`."""
    labels = {}
    for name, entry in _run_clients(run).items():
        label = entry.get("ahead_label") if isinstance(entry, dict) else None
        if isinstance(label, str) and label.strip():
            labels[name] = label.strip()
    return labels


def read_zones(run: Path) -> dict:
    """client -> ZoneInfo, from run.json (the client's time zone at collection). No run.json: no zones,
    and entry dates then keep the offset the item was stored with."""
    zones = {}
    for name, entry in _run_clients(run).items():
        tz_name = entry.get("tz") if isinstance(entry, dict) else None
        if tz_name:
            try:
                zones[name] = ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                raise RuntimeFailure(f"{run / RUN_FILE} has an unknown time zone {tz_name!r} for client {name!r}") from None
    return zones


def build_tables(loaded: Loaded, target: dict | None, cfg: dict, zones: dict, append: bool = False) -> tuple:
    """(sheets, headers, rows): `sheets` (name -> (headers, rows)) for an `.xlsx`, `headers` and `rows`
    for a `.csv`. Timesheet rows pass through `timesheet_rows_for` first, so a summary or hours client
    gets only its `Total` rows. With `append`, timesheet sheets get no totals row: the rows join a sheet
    that already has its own."""
    report, selection = loaded.report, loaded.selection
    report_type = report.get("type", "report")
    combined = selection.get("mode") == "combined"
    filtered = None
    if report_type == "timesheet":
        levels = {c["client"]: c["level"] for c in report.get("clients") or []}
        filtered = timesheet_rows_for(loaded.timesheet or [], levels)
    if target is not None:
        headers, rows = target_rows(target, report, cfg, loaded.items, timesheet_rows=filtered, zones=zones)
        sheet = target.get("sheet") or DEFAULT_SHEETS.get(report_type, "Report")
        return {sheet: (headers, rows)}, headers, rows
    if filtered is not None:
        headers = TIMESHEET_HEADERS
        sheets = timesheet_rows(filtered, totals=not append, combined=combined)
        rows = flat_rows(timesheet_rows(filtered, totals=False, combined=combined))
    else:
        headers = FLAT_HEADERS
        sheets = report_rows(report, loaded.items, combined=combined, zones=zones)
        rows = flat_rows(sheets)
    named = {name: (headers, sheet_rows) for name, sheet_rows in sheets.items()}
    return named or {DEFAULT_SHEETS.get(report_type, "Report"): (headers, [])}, headers, rows


def write_md(path: Path, text: str, append: bool) -> None:
    if append:
        try:
            existing = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RuntimeFailure(f"cannot read {path}: {exc}") from exc
        if existing:
            text = existing.rstrip("\r\n") + "\n\n" + text
    replace_via_temp(path, lambda tmp: tmp.write_bytes(text.encode("utf-8")))


def write_tables(path: Path, extension: str, tables: tuple, target: dict | None, now: datetime, *,
                 append: bool, overwrite: bool) -> None:
    sheets, headers, rows = tables
    if extension == "csv":
        write_csv(path, headers, rows, append=append)
        return
    header_row = target.get("header_row", 1) if target is not None else 1
    if (append or overwrite) and path.exists():
        if append:
            check_append(path, sheets, header_row)  # fail before taking a backup
        saved = backup(path, now)
        risky = risky_features(path)
        if risky:
            note = " Appended rows may fall outside its tables." if "tables" in risky and append else ""
            print(f"WARNING: {path} has {', '.join(risky)}; they may not survive this write.{note} "
                  f"Backup: {saved}", file=sys.stderr)
    write_xlsx(path, sheets, append=append, header_row=header_row)


def cmd_file(a) -> int:
    extension = output_format(a.out)
    if a.target and extension == "md":
        raise UsageError("targets need .xlsx or .csv")
    if extension == "html" and (a.append or a.target):
        raise UsageError("--append and --target are not supported for .html")
    loaded = load_and_validate(a)
    cfg = wsconfig.load_valid_config() if (a.target or is_bare_type(a.out)) else {}
    tables = target = None
    if extension in ("csv", "xlsx"):
        target = named_target(a.target, cfg) if a.target else None
        if extension == "csv" and target is not None and target.get("header_row", 1) != 1:
            raise UsageError(f"target {a.target!r} has header_row {target['header_row']}, which a .csv cannot use; "
                             f"use an .xlsx or a target with header_row 1")
        tables = build_tables(loaded, target, cfg, read_zones(Path(a.run)), append=a.append)
    output_dir = Path.cwd()
    if is_bare_type(a.out):
        configured = cfg.get("settings", {}).get("output_dir")
        output_dir = Path(configured) if configured else output_dir
    now = datetime.now()
    path = resolve_output(a.out, output_dir=output_dir, report_type=loaded.report["type"],
                          who=who_for(loaded.selection), now=now, append=a.append, overwrite=a.overwrite)
    subject = None
    if extension == "md":
        write_md(path, loaded.text, a.append)
    elif extension == "html":
        email = load_email()
        body = email.email_document(loaded.email_markdown)
        replace_via_temp(path, lambda tmp: tmp.write_bytes(body.encode("utf-8")))
        if loaded.selection.get("mode") != "combined":  # a combined report gets no draft
            subject = email.default_subject(loaded.report)
    else:
        write_tables(path, extension, tables, target, now, append=a.append, overwrite=a.overwrite)
    print(f"OK: wrote {path}")
    if subject is not None:
        print(f"SUBJECT: {subject}")
    return 0


def normalized_html(text: str) -> str:
    """What an editor may change without changing the email: line endings and whitespace at the end."""
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip()


def read_reviewed_html(path: Path) -> str:
    """The text of the reviewed `.html`, without a leading UTF-8 BOM."""
    try:
        return path.read_bytes().decode("utf-8-sig")
    except OSError as exc:
        raise RuntimeFailure(f"cannot read {path}: {exc}") from exc
    except UnicodeDecodeError:
        raise RuntimeFailure(f"{path} is not UTF-8; render the .html again and review it") from None


def cmd_draft(a) -> int:
    email = load_email()
    to, cc = email.parse_addresses(a.to), email.parse_addresses(a.cc)
    loaded = load_and_validate(a)
    cfg = wsconfig.load_valid_config()
    # Before the .html is read: a combined report, or a mailbox that cannot be chosen, is a usage error.
    sender = email.choose_sender(cfg, loaded.selection, a.mailbox)
    html = Path(a.html)
    reviewed = normalized_html(read_reviewed_html(html))
    if reviewed != normalized_html(email.email_document(loaded.email_markdown)):
        raise RuntimeFailure(f"the report changed since {html} was written; render the .html again and review it")
    subject = a.subject or email.default_subject(loaded.report)
    save_draft(sender.address, subject, to, cc, email.email_fragment(loaded.email_markdown))
    print(f"OK: saved a draft in {sender.address} Drafts: {subject}")
    return 0


COMMANDS = {"chat": cmd_chat, "file": cmd_file, "draft": cmd_draft}


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    return COMMANDS[a.command](a)


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
