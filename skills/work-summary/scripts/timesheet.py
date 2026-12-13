#!/usr/bin/env python3
"""
timesheet.py - estimate, adjust, and confirm a run's timesheet, and manage the ledger.

    timesheet.py estimate --run DIR
    timesheet.py adjust --run DIR (--day D [--client C] --total H | --row N --hours H)
    timesheet.py confirm --run DIR
    timesheet.py ledger list [--client C]
    timesheet.py ledger show --client C --month YYYY-MM
    timesheet.py ledger remove --client C (--all | [--date D] [--task KEY] [--month M])

estimate reads only DIR/hours-items.jsonl (written by assign.py) and DIR/run.json, and writes
timesheet-proposed.json: one row per client, day, and task, with the final hours of rows already
confirmed in the ledger (rows with item ids the ledger lacks are marked new). It prints the rows
numbered: # date client task proposed final basis flags. Items that start after the run's creation
time add no hours.
adjust updates timesheet-proposed.json: --day spreads a total over that day's rows in proportion to
their proposed hours (--client is required when the day has rows for several clients); --row sets
one row, by the number estimate printed.
estimate and adjust delete DIR/timesheet.json, so confirm again before rendering.
confirm sets every unset final_hours to proposed_hours, replaces each selected client's period in the
ledger (<home>/ledger/<client>/<yyyy-mm>.json) with the rows, and writes DIR/timesheet.json: a JSON list
of the rows with hours above 0 (date, client, project, task, task_key, proposed_hours, final_hours, basis,
items, confirmed_at), sorted by date, client, and task. It needs DIR/selection.json (from assign.py) for
the clients and run.json for their periods. A client whose rows all went away is cleared for the period.
For each client it prints "<client>: removed <n> ledger rows of <first>..<last> that this confirmation no
longer has" when earlier rows of the period are gone; a source skipped in this run drops its rows.
estimate and adjust print "<client>: confirming will remove <n> ledger rows of <first>..<last> that this
estimate no longer has" for each such client, so the count is known before confirming; they write nothing
to the ledger, and print nothing of this without DIR/selection.json.
ledger remove needs --all or at least one of --date, --task, --month.
Exit: 0 success, 1 runtime error, 2 usage error.
"""

import json
import math
import sys
from dataclasses import asdict, fields
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws import ledger  # noqa: E402
from ws.cli import ArgParser, RuntimeFailure, UsageError, run_main  # noqa: E402
from ws.fsutil import write_json_atomic  # noqa: E402
from ws.hours import Row, estimate, order_key, spread_total  # noqa: E402
from ws.items import read_items  # noqa: E402
from ws.period import client_tz  # noqa: E402
from ws.runfolder import PROPOSED_FILE, RUN_FILE, SELECTION_FILE, SHEET_FILE  # noqa: E402
from ws.times import parse_source_time  # noqa: E402

ITEMS_FILE = "hours-items.jsonl"
_ROW_FIELDS = {f.name for f in fields(Row)}


def parse_date(text: str) -> str:
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise UsageError(f"{text!r} is not a date (use YYYY-MM-DD)") from None


def parse_month(text: str) -> str:
    if not ledger.is_month(text):
        raise UsageError(f"{text!r} is not a month (use YYYY-MM)")
    return text


def number(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise UsageError(f"{text!r} is not a number") from None
    if not math.isfinite(value) or value < 0:
        raise UsageError("hours must be 0 or more")
    return value


def build_parser() -> ArgParser:
    ap = ArgParser(prog="timesheet.py", description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True, metavar="<command>")
    est = sub.add_parser("estimate", help="propose hours for a run")
    est.add_argument("--run", required=True, metavar="DIR")
    adj = sub.add_parser("adjust", help="change the final hours in the proposal")
    adj.add_argument("--run", required=True, metavar="DIR")
    adj.add_argument("--day", metavar="YYYY-MM-DD")
    adj.add_argument("--client", metavar="C")
    adj.add_argument("--total", metavar="H")
    adj.add_argument("--row", metavar="N")
    adj.add_argument("--hours", metavar="H")
    con = sub.add_parser("confirm", help="write the ledger and timesheet.json")
    con.add_argument("--run", required=True, metavar="DIR")
    led = sub.add_parser("ledger", help="list, show, or remove ledger entries")
    lsub = led.add_subparsers(dest="ledger_command", required=True, metavar="<command>")
    lst = lsub.add_parser("list", help="the months in the ledger")
    lst.add_argument("--client", metavar="C")
    show = lsub.add_parser("show", help="the rows of one month")
    show.add_argument("--client", required=True, metavar="C")
    show.add_argument("--month", required=True, metavar="YYYY-MM")
    rem = lsub.add_parser("remove", help="delete ledger entries")
    rem.add_argument("--client", required=True, metavar="C")
    rem.add_argument("--date", metavar="YYYY-MM-DD")
    rem.add_argument("--task", metavar="KEY")
    rem.add_argument("--month", metavar="YYYY-MM")
    rem.add_argument("--all", action="store_true", help="every entry of the client")
    return ap


# --------------------------------------------------------------------------- files

def write_json(path: Path, data) -> None:
    write_json_atomic(path, data, what=str(path))


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeFailure(f"cannot read {path}: {exc}") from exc
    except ValueError as exc:
        raise RuntimeFailure(f"{path} is not valid JSON: {exc}") from exc


def run_folder(text: str) -> Path:
    run_dir = Path(text)
    if not (run_dir / RUN_FILE).is_file():
        raise RuntimeFailure(f"{run_dir} is not a work-summary run folder (no {RUN_FILE})")
    return run_dir


def read_rows(run_dir: Path) -> list:
    path = run_dir / PROPOSED_FILE
    if not path.is_file():
        raise RuntimeFailure(f"no {path}; run timesheet.py estimate --run {run_dir} first")
    data = read_json(path)
    if not isinstance(data, list):
        raise RuntimeFailure(f"{path} is not a list of rows")
    rows = []
    for number_, entry in enumerate(data, 1):
        if not isinstance(entry, dict) or set(entry) - _ROW_FIELDS:
            raise RuntimeFailure(f"{path} row {number_} is not a timesheet row")
        try:
            rows.append(Row(**entry))
        except TypeError as exc:
            raise RuntimeFailure(f"{path} row {number_}: {exc}") from exc
    return rows


# --------------------------------------------------------------------------- output

def hours_text(value) -> str:
    return "-" if value is None else f"{value:g}"


def flags_text(row: Row) -> str:
    return ", ".join(flag for flag, on in (("new", row.new), ("long day", row.long_day)) if on)


def print_table(rows: list) -> None:
    header = ["#", "date", "client", "task", "proposed", "final", "basis", "flags"]
    body = [
        [str(n), r.date, r.client, r.task, hours_text(r.proposed_hours), hours_text(r.final_hours), r.basis,
         flags_text(r)]
        for n, r in enumerate(rows, 1)
    ]
    widths = [max(len(line[i]) for line in [header] + body) for i in range(len(header))]
    for line in [header] + body:
        print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(line)).rstrip())
    total = sum(r.final_hours if r.final_hours is not None else r.proposed_hours for r in rows)
    print(f"rows: {len(rows)}, total: {total:g}h")


# --------------------------------------------------------------------------- commands

def zones(cfg: dict, run_meta: dict) -> dict:
    result = {}
    for name, client_cfg in cfg["clients"].items():
        result[name] = client_tz(client_cfg)
    meta = run_meta.get("clients") if isinstance(run_meta, dict) else None
    for name, entry in (meta or {}).items():
        tz_name = entry.get("tz") if isinstance(entry, dict) else None
        if tz_name:
            try:
                result[name] = ZoneInfo(tz_name)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                raise RuntimeFailure(f"{RUN_FILE} has an unknown time zone {tz_name!r} for client {name!r}") from None
    return result


def client_period(run_meta: dict, name: str) -> tuple[datetime, datetime]:
    """The client's (start, end) from run.json, as aware datetimes."""
    clients = run_meta.get("clients") if isinstance(run_meta, dict) else None
    entry = clients.get(name) if isinstance(clients, dict) else None
    entry = entry if isinstance(entry, dict) else {}
    start = parse_source_time(entry.get("start"))
    end = parse_source_time(entry.get("end"))
    if start is None or end is None or end <= start:
        raise RuntimeFailure(f"{RUN_FILE} has no valid period for client '{name}'")
    return start, end


def delete_stale_sheet(run_dir: Path) -> None:
    """Remove timesheet.json: it no longer matches the proposal being written."""
    try:
        (run_dir / SHEET_FILE).unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeFailure(f"cannot remove {run_dir / SHEET_FILE}: {exc}") from exc


def cmd_estimate(a) -> int:
    run_dir = run_folder(a.run)
    items_path = run_dir / ITEMS_FILE
    if not items_path.is_file():
        raise RuntimeFailure(f"no {items_path}; run assign.py --run {run_dir} first")
    run_meta = read_json(run_dir / RUN_FILE)
    cfg = wsconfig.load_valid_config()
    created = run_meta.get("created") if isinstance(run_meta, dict) else None
    now = parse_source_time(created)
    if now is None:
        raise RuntimeFailure(f"{run_dir / RUN_FILE} has no valid 'created' time (got {created!r})")
    items = read_items(items_path)
    periods = {name: client_period(run_meta, name) for name in sorted({i.client for i in items if i.client})}
    rows = estimate(items, cfg["settings"]["hours"], zones(cfg, run_meta), now=now, period_by_client=periods)
    rows = ledger.reuse(rows)
    delete_stale_sheet(run_dir)
    write_json(run_dir / PROPOSED_FILE, [asdict(r) for r in rows])
    if rows:
        print_table(rows)
    else:
        print("no rows: no hours to propose")
    print_removal_preview(run_dir, run_meta, rows)
    return 0


def cmd_adjust(a) -> int:
    by_day = a.day is not None or a.total is not None or a.client is not None
    by_row = a.row is not None or a.hours is not None
    if by_day == by_row:
        raise UsageError("give --day with --total, or --row with --hours")
    run_dir = run_folder(a.run)
    rows = read_rows(run_dir)
    if by_row:
        if a.row is None or a.hours is None:
            raise UsageError("--row and --hours go together")
        try:
            index = int(a.row)
        except ValueError:
            raise UsageError(f"{a.row!r} is not a row number") from None
        if not 1 <= index <= len(rows):
            raise UsageError(f"--row must be between 1 and {len(rows)}")
        rows[index - 1].final_hours = number(a.hours)
    else:
        if a.day is None or a.total is None:
            raise UsageError("--day and --total go together")
        day, total = parse_date(a.day), number(a.total)
        chosen = [r for r in rows if r.date == day and (a.client is None or r.client == a.client)]
        if not chosen:
            where = f" for client {a.client}" if a.client else ""
            raise UsageError(f"no rows on {day}{where}")
        names = sorted({r.client for r in chosen})
        if len(names) > 1:
            raise UsageError(f"{day} has rows for several clients ({', '.join(names)}); pass --client")
        step = wsconfig.load_valid_config()["settings"]["hours"]["round_to_hours"]
        spread_total(chosen, total, step)
    delete_stale_sheet(run_dir)
    write_json(run_dir / PROPOSED_FILE, [asdict(r) for r in rows])
    print_table(rows)
    print_removal_preview(run_dir, None, rows)
    return 0


def period_days(run_meta: dict, name: str, zone) -> tuple[str, str]:
    """The first and last local day of the client's period, in its zone."""
    start, end = client_period(run_meta, name)
    last = end - timedelta(microseconds=1)
    return start.astimezone(zone).date().isoformat(), last.astimezone(zone).date().isoformat()


def period_plan(run_meta: dict, levels: dict, rows: list, zone_by_client: dict) -> list:
    """(client, first day, last day, the client's rows) for each selected client. A client without rows
    and without a valid period or zone is skipped; with rows it raises."""
    plan = []
    for client in levels:
        client_rows = [r for r in rows if r.client == client]
        try:
            if client not in zone_by_client:
                raise RuntimeFailure(f"no time zone for client '{client}' in the config or {RUN_FILE}")
            first, last = period_days(run_meta, client, zone_by_client[client])
        except RuntimeFailure:
            if client_rows:
                raise
            continue
        plan.append((client, first, last, client_rows))
    return plan


def print_removal_preview(run_dir: Path, run_meta: dict | None, rows: list) -> None:
    """Before confirming, say per client how many ledger rows of its period the rows would no longer
    have. It only informs: without a readable selection.json, or when a period cannot be worked out,
    it prints nothing (confirm reports those errors). Without run_meta it reads run.json itself, inside
    the same guard."""
    selection_path = run_dir / SELECTION_FILE
    if not selection_path.is_file():
        return
    try:
        selection = read_json(selection_path)
        levels = selection.get("levels") if isinstance(selection, dict) else None
        if not isinstance(levels, dict):
            return
        if run_meta is None:
            run_meta = read_json(run_dir / RUN_FILE)
        zone_by_client = zones(wsconfig.load_valid_config(), run_meta)
        plan = period_plan(run_meta, levels, [r for r in rows if r.client in levels], zone_by_client)
    except RuntimeFailure:
        return
    for client, first, last, client_rows in plan:
        count = ledger.unreplaced_in_period(client, first, last, client_rows)
        if count:
            print(f"{client}: confirming will remove {count} ledger rows of {first}..{last} "
                  "that this estimate no longer has")


def cmd_confirm(a) -> int:
    run_dir = run_folder(a.run)
    selection_path = run_dir / SELECTION_FILE
    if not selection_path.is_file():
        raise RuntimeFailure(f"no {SELECTION_FILE}; run assign.py --run {run_dir} first")
    selection = read_json(selection_path)
    levels = selection.get("levels") if isinstance(selection, dict) else None
    if not isinstance(levels, dict):
        raise RuntimeFailure(f"{selection_path} has no 'levels' object")
    rows = read_rows(run_dir)
    outside = sorted({r.client for r in rows if r.client not in levels})
    if outside:
        raise RuntimeFailure(f"{PROPOSED_FILE} has rows for clients not in {SELECTION_FILE}: {', '.join(outside)}")
    for row in rows:
        if row.final_hours is None:
            row.final_hours = row.proposed_hours
    run_meta = read_json(run_dir / RUN_FILE)
    zone_by_client = zones(wsconfig.load_valid_config(), run_meta)
    plan = period_plan(run_meta, levels, rows, zone_by_client)  # every period is checked before the ledger is touched
    confirmed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for client, first, last, client_rows in plan:
        removed = ledger.replace_period(client, first, last, client_rows, confirmed_at)
        if removed:
            print(f"{client}: removed {removed} ledger rows of {first}..{last} that this confirmation no longer has")
    entries = sorted(
        (ledger.stored_row(r, confirmed_at) for r in rows if r.final_hours > 0),
        key=lambda e: order_key(e["date"], e["client"], e["task"]),
    )
    write_json(run_dir / PROPOSED_FILE, [asdict(r) for r in rows])
    write_json(run_dir / SHEET_FILE, entries)
    print(f"confirmed {len(entries)} rows, {sum(e['final_hours'] for e in entries):g}h")
    print(f"wrote {run_dir / SHEET_FILE}")
    return 0


def cmd_ledger(a) -> int:
    if a.ledger_command == "list":
        names = [a.client] if a.client else ledger.clients()
        shown = 0
        for client in names:
            for month in ledger.months(client):
                rows = ledger.load(client, month)
                total = sum(r.get("final_hours") or 0 for r in rows)
                print(f"{client} {month} {len(rows)} rows {total:g}h")
                shown += 1
        if not shown:
            print("no ledger entries")
        return 0
    if a.ledger_command == "show":
        rows = ledger.load(a.client, parse_month(a.month))
        if not rows:
            print(f"no ledger entries for {a.client} {a.month}")
            return 0
        header = ["date", "task_key", "task", "proposed", "final", "basis", "confirmed_at"]
        body = [
            [r.get("date", ""), r.get("task_key", ""), r.get("task", ""), hours_text(r.get("proposed_hours")),
             hours_text(r.get("final_hours")), r.get("basis", ""), r.get("confirmed_at", "")]
            for r in rows
        ]
        widths = [max(len(line[i]) for line in [header] + body) for i in range(len(header))]
        for line in [header] + body:
            print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(line)).rstrip())
        return 0
    filters = (a.date, a.task, a.month)
    if a.all == any(f is not None for f in filters):
        raise UsageError("give --all, or at least one of --date, --task, --month")
    day = parse_date(a.date) if a.date else None
    month = parse_month(a.month) if a.month else None
    removed = ledger.remove(a.client, day, a.task, month)
    print(f"removed {removed} entries")
    return 0


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    if a.command == "estimate":
        return cmd_estimate(a)
    if a.command == "adjust":
        return cmd_adjust(a)
    if a.command == "confirm":
        return cmd_confirm(a)
    return cmd_ledger(a)


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
