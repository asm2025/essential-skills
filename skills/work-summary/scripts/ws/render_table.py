"""Tabular output: report and timesheet rows, and the `.csv` and `.xlsx` writers.

Rows come only from the validated report (and the confirmed timesheet rows, already filtered by
`ws.report.timesheet_rows_for`); nothing here reads an item's title or detail. Every write goes to a
temp file next to the target and then `os.replace` (see `ws.fsutil.replace_via_temp`).
"""

import csv
import io
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from ws.cli import RuntimeFailure
from ws.fsutil import replace_via_temp
from ws.output import TIMESTAMP
from ws.report import SECTIONS
from ws.times import parse_source_time

FLAT_HEADERS = ["date", "client", "section", "item", "source", "link"]
TIMESHEET_HEADERS = ["date", "client", "project", "task", "proposed_hours", "basis", "final_hours"]

SUMMARY = "Summary"
UNASSIGNED = "Unassigned"
UNASSIGNED_CLIENT = "unassigned"
MAX_SHEET_NAME = 31
MAX_CELL = 32767
BOM = b"\xef\xbb\xbf"

_RISKY = (
    ("xl/charts/", "charts"),
    ("xl/drawings/", "drawings"),
    ("xl/media/", "images"),
    ("xl/pivotTables/", "pivot tables"),
    ("xl/tables/", "tables"),
)


# ------------------------------------------------------------------------------------------ sheet names

def sheet_name(name: str) -> str:
    """An Excel-safe sheet name: no `[]:*?/\\`, no edge apostrophes, at most 31 characters."""
    cleaned = re.sub(r"[\[\]:*?/\\]", "_", str(name)).strip().strip("'")
    return cleaned[:MAX_SHEET_NAME].strip().strip("'") or "Sheet"


def _unique(name: str, used: set) -> str:
    """`sheet_name`, made unique case-insensitively against `used` (Excel ignores case)."""
    base = sheet_name(name)
    candidate, number = base, 1
    while candidate.lower() in used:
        number += 1
        suffix = f" ({number})"
        candidate = base[:MAX_SHEET_NAME - len(suffix)] + suffix
    used.add(candidate.lower())
    return candidate


# ------------------------------------------------------------------------------------------ report rows

def entry_date(entry: dict, items_by_id: dict, fallback: str, zone=None) -> str:
    """The date of the earliest item of the entry (`YYYY-MM-DD`), else `fallback`.

    Item starts are compared as instants. With a `zone` (the client's time zone from run.json) the
    date is that of the instant in the zone; without one, the date as written in the item's own offset.
    """
    moments = []
    for item_id in entry.get("items") or []:
        item = items_by_id.get(item_id)
        moment = parse_source_time(item.start) if item is not None else None
        if moment is not None:
            moments.append(moment)
    if not moments:
        return fallback
    earliest = min(moments)
    return (earliest.astimezone(zone) if zone is not None else earliest).date().isoformat()


def entry_sources(entry: dict, items_by_id: dict) -> list:
    """The sources of the entry's items, each once, in order."""
    found: dict = {}
    for item_id in entry.get("items") or []:
        item = items_by_id.get(item_id)
        if item is not None:
            for source in item.sources or [item.source]:
                found.setdefault(source, None)
    return list(found)


def entry_link(entry: dict, items_by_id: dict) -> str:
    """The entry's link, else the first item link."""
    if entry.get("link"):
        return entry["link"]
    for item_id in entry.get("items") or []:
        item = items_by_id.get(item_id)
        if item is not None and item.link:
            return item.link
    return ""


def _fmt_number(value) -> str:
    return f"{round(float(value), 2):g}"


def report_rows(report: dict, items_by_id: dict, combined: bool = False, zones: dict | None = None) -> dict:
    """Flat rows per sheet: a sheet per client, `Summary` first in a combined report, `Unassigned` last.

    Each row is `[date, client, section, item, source, link]`. `date` is the earliest item date of
    the entry, else the period start. An hours-level client has no sections, so its sheet holds one
    `hours` row carrying its hours total. `combined` (the selection's mode) adds the
    `Summary` sheet. `zones` maps client -> ZoneInfo for the entry dates.
    """
    start = report["period"]["start"]
    clients = report.get("clients") or []
    unassigned = report.get("unassigned") or []
    zones = zones or {}
    used = {SUMMARY.lower()}
    sheets: dict = {}
    summary: list = []
    for client in clients:
        name = client["client"]
        rows = []
        sections = client.get("sections") or {}
        for section in SECTIONS.get(report.get("type", "report"), ()):
            for entry in sections.get(section) or []:
                rows.append([entry_date(entry, items_by_id, start, zones.get(name)), name, section, entry["text"],
                             ", ".join(entry_sources(entry, items_by_id)), entry_link(entry, items_by_id)])
        if client.get("level") == "hours" and client.get("hours_total") is not None:
            rows.append([start, name, "hours", _fmt_number(client["hours_total"]), "", ""])
        sheets[_unique(name, used)] = rows
        summary.extend(rows)
    if unassigned:
        rows = [[entry_date(e, items_by_id, start), UNASSIGNED_CLIENT, "", e["text"],
                 ", ".join(entry_sources(e, items_by_id)), entry_link(e, items_by_id)] for e in unassigned]
        sheets[_unique(UNASSIGNED, used)] = rows
        summary.extend(rows)
    return {SUMMARY: summary, **sheets} if combined else sheets


def timesheet_rows(rows: list, totals: bool, combined: bool = False) -> dict:
    """Timesheet rows per sheet (`[date, client, project, task, proposed_hours, basis, final_hours]`).

    `rows` must already be filtered with `ws.report.timesheet_rows_for`. With `totals`, each sheet
    ends in `["Total", client, "", "", sum, "", sum]`; a `.csv` passes `totals=False`, since its rows
    are meant to be pasted into a larger sheet. `combined` adds a `Summary` sheet.
    """
    used = {SUMMARY.lower()}
    sheets: dict = {}
    names: dict = {}
    for row in rows:
        client = row["client"]
        if client not in names:
            names[client] = _unique(client, used)
            sheets[names[client]] = []
        sheets[names[client]].append([row.get("date"), client, row.get("project") or "", row.get("task") or "",
                                      row.get("proposed_hours") or 0, row.get("basis") or "", row["final_hours"]])
    summary = [r for sheet_rows in sheets.values() for r in sheet_rows]
    if totals:
        for client, name in names.items():
            sheets[name].append(_total_row(client, sheets[name]))
        if combined:
            summary.append(_total_row("", summary))
    return {SUMMARY: summary, **sheets} if combined else sheets


def _total_row(client: str, rows: list) -> list:
    return ["Total", client, "", "", round(sum(r[4] for r in rows), 4), "", round(sum(r[6] for r in rows), 4)]


def flat_rows(sheets: dict) -> list:
    """Every row once, for a `.csv`: the `Summary` sheet repeats the others, so it is left out."""
    return [row for name, rows in sheets.items() if name != SUMMARY for row in rows]


# ------------------------------------------------------------------------------------------ csv

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value) -> str:
    """A cell as `.csv` text. Third-party text must never start a formula in Excel or LibreOffice:
    a line starting with `- ` (the bullet form) becomes `\u2022 `, and any text that still starts with
    `=`, `+`, `-`, `@`, TAB, or CR gets a leading `'`. Numbers are written as numbers."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return f"{round(value, 4):.4f}".rstrip("0").rstrip(".")
    if isinstance(value, int):
        return str(value)
    text = re.sub(r"(?m)^- ", "\u2022 ", str(value))
    return "'" + text if text.startswith(_FORMULA_START) else text


def _locked(path: Path, exc: Exception) -> RuntimeFailure:
    if isinstance(exc, PermissionError):
        return RuntimeFailure(f"{path} is open in another program or read-only")
    return RuntimeFailure(f"cannot read {path}: {exc}")


def write_csv(path, headers: list, rows: list, append: bool) -> None:
    """Write a UTF-8 `.csv` with a BOM (Excel then reads Arabic and other non-ASCII text).

    With `append` the header must match the file's first row (`RuntimeFailure("header differs")`
    otherwise), the rows go after the existing content, and no second BOM is ever written; an empty
    existing file is treated as new.
    """
    path = Path(path)
    existing = b""
    if append:
        try:
            existing = path.read_bytes()
        except OSError as exc:
            raise _locked(path, exc) from exc
    terminator = "\n" if b"\n" in existing and b"\r\n" not in existing else "\r\n"
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator=terminator)
    if existing:
        try:
            first = next(csv.reader(io.StringIO(existing.decode("utf-8-sig"), newline="")), [])
        except UnicodeDecodeError as exc:
            raise RuntimeFailure(f"cannot append to {path}: it is not UTF-8 text") from exc
        if [c.strip() for c in first] != [_csv_cell(h) for h in headers]:
            raise RuntimeFailure(f"header differs: {path} starts with {first}, not {list(headers)}")
    else:
        writer.writerow([_csv_cell(h) for h in headers])
    for row in rows:
        writer.writerow([_csv_cell(c) for c in row])
    body = buffer.getvalue().encode("utf-8")
    if existing:
        glue = b"" if existing.endswith((b"\n", b"\r")) else terminator.encode()
        data = existing + glue + body
    else:
        data = BOM + body
    replace_via_temp(path, lambda tmp: tmp.write_bytes(data))


# ------------------------------------------------------------------------------------------ xlsx

def _cell_value(value):
    """A value safe to put in a cell: no control characters, no formula, within Excel's size limit."""
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)[:MAX_CELL]
    return value


def _put(ws, row: int, column: int, value) -> None:
    cell = ws.cell(row, column, _cell_value(value))
    if isinstance(cell.value, str) and cell.data_type == "f":
        cell.data_type = "s"  # text that starts with "=" is data, never a formula


def _write_headers(ws, header_row: int, headers: list) -> None:
    for column, name in enumerate(headers, 1):
        _put(ws, header_row, column, name)
        ws.cell(header_row, column).font = Font(bold=True)


def _fit_widths(ws, headers: list, rows: list) -> None:
    for column, name in enumerate(headers, 1):
        longest = max([len(str(name))] + [len(str(r[column - 1]).split("\n")[0]) for r in rows if column <= len(r)])
        ws.column_dimensions[get_column_letter(column)].width = min(max(longest + 2, 8), 60)


def _header_map(ws, header_row: int) -> dict:
    found: dict = {}
    for cell in ws[header_row]:
        text = str(cell.value).strip().casefold() if cell.value is not None else ""
        if text:
            found.setdefault(text, cell.column)
    return found


def _last_row(ws, header_row: int) -> int:
    """The last row below the header that holds a value (the header row itself when none does)."""
    for number in range(ws.max_row, header_row, -1):
        if any(c.value is not None and str(c.value).strip() != "" for c in ws[number]):
            return number
    return header_row


def _missing(headers: list, columns: dict) -> list:
    return [h for h in headers if str(h).strip().casefold() not in columns]


def _no_column(name: str, missing: list, header_row: int) -> RuntimeFailure:
    return RuntimeFailure(f"sheet {name!r} has no column {', '.join(repr(m) for m in missing)} in row {header_row}")


def _append_to(ws, name: str, headers: list, rows: list, header_row: int) -> None:
    columns = _header_map(ws, header_row)
    if not columns:
        _write_headers(ws, header_row, headers)
        columns = _header_map(ws, header_row)
    missing = _missing(headers, columns)
    if missing:
        raise _no_column(name, missing, header_row)
    number = _last_row(ws, header_row)
    for row in rows:
        number += 1
        for header, value in zip(headers, row):
            _put(ws, number, columns[str(header).strip().casefold()], value)


def _existing_sheet(by_name: dict, name: str):
    """The workbook's sheet for a configured name: found by the name itself or by its sanitized form."""
    return by_name.get(name.casefold()) or by_name.get(sheet_name(name).casefold())


def check_append(path, sheets: dict, header_row: int = 1) -> None:
    """Raise the RuntimeFailure `write_xlsx(append=True)` would raise for a missing column, writing nothing
    (so the caller can fail before it takes a backup)."""
    wb = _open_existing(Path(path))
    by_name = {n.casefold(): n for n in wb.sheetnames}
    for name, (headers, _rows) in sheets.items():
        existing = _existing_sheet(by_name, name)
        if existing is None:
            continue
        columns = _header_map(wb[existing], header_row)
        missing = _missing(headers, columns) if columns else []
        if missing:
            raise _no_column(existing, missing, header_row)


def _open_existing(path: Path):
    try:
        return openpyxl.load_workbook(path)
    except OSError as exc:
        raise _locked(path, exc) from exc
    except Exception as exc:  # a corrupt or non-workbook file: zip, XML, and key errors vary
        raise RuntimeFailure(f"cannot read {path} as a workbook: {exc}") from exc


def write_xlsx(path, sheets: dict, append: bool, header_row: int = 1) -> None:
    """Write `sheets` (name -> (headers, rows)) to a workbook.

    A new file gets a bold header row at `header_row` and the rows below it. With `append`, the
    existing workbook is opened and each sheet's rows go under its last non-empty row below
    `header_row`, matched to columns by header text (case-insensitive); a sheet that is missing is
    created, and a header that the sheet lacks is a RuntimeFailure that writes nothing.
    """
    path = Path(path)
    if not sheets:
        raise RuntimeFailure("nothing to write: no sheets")

    def fill(tmp: Path) -> None:
        if append:
            wb = _open_existing(path)
            by_name = {n.casefold(): n for n in wb.sheetnames}
        else:
            wb = openpyxl.Workbook()
            wb.remove(wb.active)
            by_name = {}
        for name, (headers, rows) in sheets.items():
            existing = _existing_sheet(by_name, name)
            if existing is not None:
                _append_to(wb[existing], existing, headers, rows, header_row)
                continue
            ws = wb.create_sheet(sheet_name(name))
            _write_headers(ws, header_row, headers)
            for offset, row in enumerate(rows, 1):
                for column, value in enumerate(row, 1):
                    _put(ws, header_row + offset, column, value)
            _fit_widths(ws, headers, rows)
        wb.save(tmp)

    replace_via_temp(path, fill)


# ------------------------------------------------------------------------------------------ backup, risk

def backup(path, now: datetime) -> Path:
    """Copy `path` to `<stem>.bak-<timestamp><suffix>` beside it (never over an earlier backup)."""
    path = Path(path)
    stamp = now.strftime(TIMESTAMP)
    target = path.with_name(f"{path.stem}.bak-{stamp}{path.suffix}")
    number = 1
    while target.exists():
        number += 1
        target = path.with_name(f"{path.stem}.bak-{stamp}-{number}{path.suffix}")
    try:
        shutil.copyfile(path, target)
    except PermissionError as exc:
        raise RuntimeFailure(f"{path} is open in another program or read-only") from exc
    except OSError as exc:
        raise RuntimeFailure(f"cannot back up {path} before changing it: {exc}") from exc
    return target


def risky_features(path) -> list:
    """What the workbook holds that `openpyxl` may drop on save: charts, drawings, images, pivot tables."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (OSError, zipfile.BadZipFile):
        return []
    return [label for prefix, label in _RISKY if any(n.startswith(prefix) for n in names)]
