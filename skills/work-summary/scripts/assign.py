#!/usr/bin/env python3
"""
assign.py - assign clients, merge duplicate meetings, and filter a run's items for an audience.

    assign.py --run DIR (--audience A | --client C | --combined)

Reads every items-*.jsonl in DIR (the readers' and the agent's items-connector-*.jsonl) and writes
report-items.jsonl, hours-items.jsonl, unassigned.jsonl, and selection.json (DIR must hold run.json):
{"mode": "audience"|"client"|"combined", "name", "levels", "counts": {client: n}, "unassigned": n,
"dropped_other_clients": n, "duplicate_ids": n}. The four outputs of an earlier run, and the
timesheet-proposed.json and timesheet.json derived from them, are deleted first (once the run
folder is known), so a failed run leaves nothing to read.
With none of the three options, the only configured client is used; with several, it is an error.

report-items.jsonl is the only file a report may be written from: it holds the selected clients'
items, without the email, meeting, chat, and transcript items of a summary client and without any
item of an hours client. hours-items.jsonl holds every selected client's items (timesheet.py reads
it). unassigned.jsonl holds the items that got no client. With --combined the unassigned items are
also in report-items.jsonl. counts are the items per selected client in hours-items.jsonl.
Meetings that start after the run began (run.json `created`) get the `upcoming` flag, connector items included, before any merging.
Items with a duplicate id across files keep the first (duplicate_ids counts the dropped ones);
dropped_other_clients counts items of clients outside the selection. An invalid item line exits 1, naming the
file and line.
Exit: 0 success, 1 runtime error, 2 usage error.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.assign import (  # noqa: E402
    apply_default_client, assign_clients, count_dropped, levels_for, merge_meetings, select_items,
)
from ws.cli import ArgParser, RuntimeFailure, UsageError, run_main  # noqa: E402
from ws.fsutil import write_json_atomic, write_text_atomic  # noqa: E402
from ws.items import items_to_text, read_items  # noqa: E402
from ws.runfolder import DERIVED_FILES, RUN_FILE, SELECTION_FILE as SELECTION  # noqa: E402
from ws.times import parse_source_time  # noqa: E402
from ws.upcoming import flag_upcoming  # noqa: E402

OUTPUTS = DERIVED_FILES  # the four outputs and the timesheet files derived from them


def build_parser() -> ArgParser:
    ap = ArgParser(prog="assign.py", description=__doc__)
    ap.add_argument("--run", required=True, metavar="DIR", help="the run folder")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--audience", metavar="A", help="an audience from the config")
    group.add_argument("--client", metavar="C", help="one client, at the full level")
    group.add_argument("--combined", action="store_true", help="every client at full, plus Unassigned")
    return ap


def read_run_items(run_dir: Path) -> tuple:
    """(items, duplicates): the first item of each id, and how many later ones were dropped."""
    items, seen, duplicates = [], set(), 0
    for path in sorted(run_dir.glob("items-*.jsonl")):
        for item in read_items(path):
            if item.id in seen:
                duplicates += 1
                continue
            seen.add(item.id)
            items.append(item)
    return items, duplicates


def flag_upcoming_by_run_time(items: list, run_dir: Path) -> list:
    """Flag meetings that start after the run began, connector items included (`collect.py` flags only
    its readers' items). Skipped when run.json holds no valid `created` time. Run before merging, so a
    meeting that has not happened is never merged into one that has."""
    try:
        meta = json.loads((run_dir / RUN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return items
    now = parse_source_time(meta.get("created")) if isinstance(meta, dict) else None
    return flag_upcoming(items, now) if now is not None else items


def remove_outputs(run_dir: Path) -> None:
    """Delete the outputs of an earlier run and what timesheet.py derived from them (and temp files),
    so a failed run leaves nothing stale."""
    for name in OUTPUTS:
        for path in [run_dir / name, *run_dir.glob(name + ".*tmp")]:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise RuntimeFailure(f"cannot remove {path}: {exc}") from exc


def write_atomic(path: Path, items) -> int:
    items = list(items)
    write_text_atomic(path, items_to_text(items), what=str(path))
    return len(items)


def clean_after_bad_arguments(argv) -> None:
    """A bad command line (two choices, a typo) still must not leave an earlier run's outputs."""
    probe = ArgParser(add_help=False)
    probe.add_argument("--run")
    try:
        known, _ = probe.parse_known_args(list(argv))
    except UsageError:
        return
    if known.run and (Path(known.run) / RUN_FILE).is_file():
        try:
            remove_outputs(Path(known.run))
        except RuntimeFailure as exc:
            # The command line is the error to report (exit 2); say that the cleanup failed as well.
            print(f"WARNING: {exc}", file=sys.stderr)


def main(argv) -> int:
    try:
        a = build_parser().parse_args(argv)
    except UsageError:
        clean_after_bad_arguments(argv)
        raise
    run_dir = Path(a.run)
    if not run_dir.is_dir():
        raise RuntimeFailure(f"{run_dir} is not a folder")
    if not (run_dir / RUN_FILE).is_file():
        raise RuntimeFailure(f"{run_dir} is not a work-summary run folder (no {RUN_FILE})")
    # From here on a failure must leave no outputs: an earlier run's files would be stale.
    remove_outputs(run_dir)
    cfg = wsconfig.load_valid_config()
    levels = levels_for(cfg, a.audience, a.client, a.combined)
    if a.audience:
        mode, name = "audience", a.audience
    elif a.combined:
        mode, name = "combined", None
    else:
        mode, name = "client", a.client or next(iter(levels))

    read, duplicates = read_run_items(run_dir)
    read = flag_upcoming_by_run_time(read, run_dir)
    # The default client comes after the first merge, so a recording never leaves its own client for it.
    items = merge_meetings(
        apply_default_client(merge_meetings(assign_clients(read, cfg), cfg), cfg), cfg, keep_multi_client_loose=True,
    )
    report, hours, unassigned = select_items(items, levels, a.combined)
    dropped = count_dropped(items, levels)

    counts = {client: 0 for client in levels}
    for item in hours:
        counts[item.client] += 1
    selection = {
        "mode": mode, "name": name, "levels": levels, "counts": counts, "unassigned": len(unassigned),
        "dropped_other_clients": dropped, "duplicate_ids": duplicates,
    }

    write_atomic(run_dir / "report-items.jsonl", report)
    write_atomic(run_dir / "hours-items.jsonl", hours)
    write_atomic(run_dir / "unassigned.jsonl", unassigned)
    write_json_atomic(run_dir / SELECTION, selection, what=str(run_dir / SELECTION))

    print(f"report-items: {len(report)}")
    print(f"hours-items: {len(hours)}")
    for client, level in levels.items():
        print(f"  {client} ({'full' if a.combined else level}): {counts[client]} items")
    print(f"unassigned: {len(unassigned)}")
    print(f"dropped_other_clients: {dropped}")
    print(f"duplicate_ids: {duplicates}")
    return 0


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
