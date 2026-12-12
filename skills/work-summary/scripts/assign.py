#!/usr/bin/env python3
"""
assign.py - assign clients, merge duplicate meetings, and filter a run's items for an audience.

    assign.py --run DIR (--audience A | --client C | --combined)

Reads every items-*.jsonl in DIR (the readers' and the agent's items-connector-*.jsonl) and writes
report-items.jsonl, hours-items.jsonl, unassigned.jsonl, and selection.json:
{"mode": "audience"|"client"|"combined", "name", "levels", "counts": {client: n}, "unassigned": n}.
With none of the three options, the only configured client is used; with several, it is an error.

report-items.jsonl is the only file a report may be written from: it holds the selected clients'
items, without the email, meeting, chat, and transcript items of a summary client and without any
item of an hours client. hours-items.jsonl holds every selected client's items (timesheet.py reads
it). unassigned.jsonl holds the items that got no client. With --combined the unassigned items are
also in report-items.jsonl. counts are the items per selected client in hours-items.jsonl.
Items with a duplicate id across files keep the first. An invalid item line exits 1, naming the
file and line.
Exit: 0 success, 1 runtime error, 2 usage error.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.assign import assign_clients, levels_for, merge_meetings, select_items  # noqa: E402
from ws.cli import ArgParser, RuntimeFailure, run_main  # noqa: E402
from ws.items import read_items, write_items  # noqa: E402

OUTPUTS = ("report-items.jsonl", "hours-items.jsonl", "unassigned.jsonl")
SELECTION = "selection.json"


def build_parser() -> ArgParser:
    ap = ArgParser(prog="assign.py", description=__doc__)
    ap.add_argument("--run", required=True, metavar="DIR", help="the run folder")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--audience", metavar="A", help="an audience from the config")
    group.add_argument("--client", metavar="C", help="one client, at the full level")
    group.add_argument("--combined", action="store_true", help="every client at full, plus Unassigned")
    return ap


def read_run_items(run_dir: Path) -> list:
    items, seen = [], set()
    for path in sorted(run_dir.glob("items-*.jsonl")):
        if path.name in OUTPUTS:
            continue
        for item in read_items(path):
            if item.id not in seen:
                seen.add(item.id)
                items.append(item)
    return items


def write_atomic(path: Path, items) -> int:
    tmp = path.with_name(path.name + ".tmp")
    count = write_items(tmp, items)
    os.replace(tmp, path)
    return count


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    run_dir = Path(a.run)
    if not run_dir.is_dir():
        raise RuntimeFailure(f"{run_dir} is not a folder")
    cfg = wsconfig.load_config()
    levels = levels_for(cfg, a.audience, a.client, a.combined)
    if a.audience:
        mode, name = "audience", a.audience
    elif a.combined:
        mode, name = "combined", None
    else:
        mode, name = "client", a.client or next(iter(levels))

    items = merge_meetings(assign_clients(read_run_items(run_dir), cfg), cfg)
    report, hours, unassigned = select_items(items, levels, a.combined)

    counts = {client: 0 for client in levels}
    for item in hours:
        counts[item.client] += 1
    selection = {
        "mode": mode, "name": name, "levels": levels, "counts": counts, "unassigned": len(unassigned),
    }

    write_atomic(run_dir / "report-items.jsonl", report)
    write_atomic(run_dir / "hours-items.jsonl", hours)
    write_atomic(run_dir / "unassigned.jsonl", unassigned)
    tmp = run_dir / (SELECTION + ".tmp")
    tmp.write_text(json.dumps(selection, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, run_dir / SELECTION)

    print(f"report-items: {len(report)}")
    print(f"hours-items: {len(hours)}")
    for client, level in levels.items():
        print(f"  {client} ({'full' if a.combined else level}): {counts[client]} items")
    print(f"unassigned: {len(unassigned)}")
    return 0


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
