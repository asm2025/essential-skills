"""The ledger of confirmed timesheet rows: <home>/ledger/<client>/<yyyy-mm>.json.

Each file is a JSON list with one entry per row: date, client, project, task, task_key,
proposed_hours, final_hours, basis, items, and confirmed_at. A row is identified by
(date, client, task_key), and its file is chosen by the month of its date. `replace_period` swaps a
client's whole period for new rows; `upsert` only adds or replaces single rows.
"""

import json
import re
from dataclasses import replace
from pathlib import Path

from ws.cli import RuntimeFailure
from ws.fsutil import write_json_atomic
from ws.hours import Row, order_key
from ws.paths import ledger_dir

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_STORED = (
    "date", "client", "project", "task", "task_key", "proposed_hours", "final_hours", "basis", "items",
    "confirmed_at",
)


def _client_dir(client: str) -> Path:
    if not client or client in (".", "..") or any(c in client for c in '/\\:*?"<>|'):
        raise RuntimeFailure(f"client name {client!r} cannot be used as a ledger folder name")
    return ledger_dir() / client


def _path(client: str, month: str) -> Path:
    if not is_month(month):
        raise RuntimeFailure(f"{month!r} is not a month (use YYYY-MM)")
    return _client_dir(client) / f"{month}.json"


def is_month(text: str) -> bool:
    return bool(_MONTH_RE.match(text or ""))


def months(client: str) -> list[str]:
    """The months that have a ledger file for the client, oldest first."""
    folder = _client_dir(client)
    if not folder.is_dir():
        return []
    return sorted(p.stem for p in folder.glob("*.json") if _MONTH_RE.match(p.stem))


def clients() -> list[str]:
    root = ledger_dir()
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir())


def load(client: str, month: str) -> list[dict]:
    path = _path(client, month)
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeFailure(f"cannot read the ledger file {path}: {exc}") from exc
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise RuntimeFailure(f"the ledger file {path} is not a list of rows")
    return rows


def save(client: str, month: str, rows: list) -> None:
    """Write the month file atomically."""
    path = _path(client, month)
    write_json_atomic(path, rows, what=f"the ledger file {path}")


def _sort_key(row: dict) -> tuple:
    return order_key(row.get("date", ""), row.get("client", ""), row.get("task", ""), row.get("task_key", ""))


def reuse(rows: list) -> list:
    """Rows with the confirmed final_hours of the ledger; new when they hold item ids it lacks."""
    cache: dict = {}
    result = []
    for row in rows:
        month = row.date[:7]
        key = (row.client, month)
        if key not in cache:
            cache[key] = {
                (r.get("date"), r.get("task_key")): r for r in load(row.client, month)
            }
        stored = cache[key].get((row.date, row.task_key))
        if stored is None or stored.get("final_hours") is None:
            result.append(row)
            continue
        known = set(stored.get("items") or [])
        result.append(replace(row, final_hours=stored["final_hours"], new=bool(set(row.items) - known)))
    return result


def stored_row(row: Row, confirmed_at: str) -> dict:
    """The ledger entry for a row; its final_hours must be set."""
    if row.final_hours is None:
        raise RuntimeFailure(f"row {row.date} {row.client} {row.task_key} has no final_hours")
    entry = {
        "date": row.date, "client": row.client, "project": row.project, "task": row.task,
        "task_key": row.task_key, "proposed_hours": row.proposed_hours, "final_hours": row.final_hours,
        "basis": row.basis, "items": list(row.items), "confirmed_at": confirmed_at,
    }
    return {name: entry[name] for name in _STORED}


def upsert(rows: list, confirmed_at: str) -> None:
    """Write the rows into their month files, replacing an entry with the same date and task_key."""
    entries = [stored_row(row, confirmed_at) for row in rows]  # validate before writing anything
    grouped: dict = {}
    for entry in entries:
        grouped.setdefault((entry["client"], entry["date"][:7]), []).append(entry)
    for (client, month), new_entries in grouped.items():
        current = {(r.get("date"), r.get("task_key")): r for r in load(client, month)}
        for entry in new_entries:
            current[(entry["date"], entry["task_key"])] = entry
        save(client, month, sorted(current.values(), key=_sort_key))


def unreplaced_in_period(client: str, first_day: str, last_day: str, rows: list) -> int:
    """How many ledger entries of the client dated first_day to last_day (ISO dates, both included) the
    rows would not replace (same date and task_key). Writes nothing; rows need only date and task_key."""
    replaced = {(row.date, row.task_key) for row in rows}
    count = 0
    for month in months(client):
        if not first_day[:7] <= month <= last_day[:7]:
            continue
        count += sum(
            1 for r in load(client, month)
            if first_day <= str(r.get("date", "")) <= last_day and (r.get("date"), r.get("task_key")) not in replaced
        )
    return count


def replace_period(client: str, first_day: str, last_day: str, rows: list, confirmed_at: str) -> int:
    """Delete every entry of the client dated first_day to last_day (ISO dates, both included), then
    write the rows as `upsert` does. A month file left empty is deleted.

    Returns how many deleted entries the rows do not replace (see `unreplaced_in_period`). Every row
    must belong to the client and have final_hours; nothing is written otherwise.
    """
    entries = [stored_row(row, confirmed_at) for row in rows]  # validate before writing anything
    wrong = sorted({e["client"] for e in entries if e["client"] != client})
    if wrong:
        raise RuntimeFailure(f"cannot replace the period of {client} with rows of {', '.join(wrong)}")
    dropped = unreplaced_in_period(client, first_day, last_day, rows)
    for month in months(client):
        if not first_day[:7] <= month <= last_day[:7]:
            continue
        current = load(client, month)
        kept = [r for r in current if not first_day <= str(r.get("date", "")) <= last_day]
        if len(kept) == len(current):
            continue
        if kept:
            save(client, month, kept)
        else:
            try:
                _path(client, month).unlink()
            except OSError as exc:
                raise RuntimeFailure(f"cannot remove the ledger file {_path(client, month)}: {exc}") from exc
    upsert(rows, confirmed_at)
    return dropped


def remove(client: str, date: str | None, task_key: str | None, month: str | None) -> int:
    """Delete the matching entries (every given filter must match); a file left empty is deleted."""
    if month is not None:
        chosen = [month]
    elif date is not None:
        chosen = [date[:7]]
    else:
        chosen = months(client)
    removed = 0
    for name in chosen:
        rows = load(client, name)
        kept = [
            r for r in rows
            if not ((date is None or r.get("date") == date) and (task_key is None or r.get("task_key") == task_key))
        ]
        if len(kept) == len(rows):
            continue
        removed += len(rows) - len(kept)
        if kept:
            save(client, name, kept)
        else:
            try:
                _path(client, name).unlink()
            except OSError as exc:
                raise RuntimeFailure(f"cannot remove the ledger file {_path(client, name)}: {exc}") from exc
    return removed
