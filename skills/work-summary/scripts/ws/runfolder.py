"""The files a run folder holds, in one place.

`collect.py run` only fills an empty folder, and `collect.py cleanup` deletes a folder only when every
entry in it is one of the names below (or a temp file of one of them). assign.py and timesheet.py
delete the derived files of an earlier run through `DERIVED_FILES`.
"""

import fnmatch
from pathlib import Path

RUN_FILE = "run.json"
SOURCES_FILE = "sources.json"
SELECTION_FILE = "selection.json"
ASSIGN_OUTPUTS = ("report-items.jsonl", "hours-items.jsonl", "unassigned.jsonl", SELECTION_FILE)
PROPOSED_FILE = "timesheet-proposed.json"
SHEET_FILE = "timesheet.json"
REPORT_FILE = "report.json"
ITEMS_PATTERN = "items-*.jsonl"

# Everything assign.py derives from the items, and everything timesheet.py derives from that.
DERIVED_FILES = (*ASSIGN_OUTPUTS, PROPOSED_FILE, SHEET_FILE)
KNOWN_FILES = (RUN_FILE, SOURCES_FILE, REPORT_FILE, *DERIVED_FILES)


def is_known_name(name: str) -> bool:
    """True for a file the skill's scripts or the report step put in a run folder."""
    if fnmatch.fnmatchcase(name, ITEMS_PATTERN) or fnmatch.fnmatchcase(name, ITEMS_PATTERN + ".*tmp*"):
        return True
    return any(name == known or fnmatch.fnmatchcase(name, known + ".*tmp*") for known in KNOWN_FILES)


def foreign_entries(run_dir: Path) -> list:
    """The names in run_dir that are not run files (a sub folder always counts as foreign)."""
    return sorted(
        entry.name for entry in Path(run_dir).iterdir()
        if entry.is_symlink() or not entry.is_file() or not is_known_name(entry.name)
    )
