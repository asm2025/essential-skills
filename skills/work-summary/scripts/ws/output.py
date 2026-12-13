"""Where a rendered report goes: the output path, its timestamp, and the checks before writing."""

import re
from datetime import datetime
from pathlib import Path

from ws.cli import UsageError

FORMATS = ("md", "html", "xlsx", "csv")
TIMESTAMP = "%Y%m%d%H%M%S"


def is_bare_type(out: str) -> bool:
    """True for `md`, `html`, `xlsx`, or `csv` given on its own (not a path)."""
    return out.lower() in FORMATS


def output_format(out: str) -> str:
    """`md`, `html`, `xlsx`, or `csv`, from a bare type or a path's extension. Anything else is a UsageError."""
    if is_bare_type(out):
        return out.lower()
    suffix = Path(out).suffix.lower()
    if suffix.lstrip(".") in FORMATS:
        return suffix.lstrip(".")
    shown = suffix or "no extension"
    raise UsageError(f"cannot write {out!r}: {shown} is not supported (use .md, .html, .xlsx, or .csv)")


def _safe(text: str) -> str:
    return re.sub(r"[\\/:*?\"<>|\s]+", "-", text).strip("-") or "report"


def resolve_output(out: str, *, output_dir: Path, report_type: str, who: str, now: datetime,
                   append: bool, overwrite: bool) -> Path:
    """The file to write.

    A path `<dir>/<name>.<ext>` becomes `<dir>/<timestamp>-<name>.<ext>`; a bare type becomes
    `<output_dir>/<timestamp>-<report_type>-<who>.<ext>`. With `append` or `overwrite` the path is
    used exactly as given (`append` needs it to exist). Otherwise an existing file is refused.
    """
    extension = output_format(out)
    if append and overwrite:
        raise UsageError("give only one of --append and --overwrite")
    bare = is_bare_type(out)
    stamp = now.strftime(TIMESTAMP)
    if append or overwrite:
        if bare:
            flag = "--append" if append else "--overwrite"
            raise UsageError(f"{flag} needs a path to an existing file, not {out!r}")
        path = Path(out)
        if append and not path.exists():
            raise UsageError(f"{path} does not exist, so there is nothing to append to")
        return path
    if bare:
        path = Path(output_dir) / f"{stamp}-{_safe(report_type)}-{_safe(who)}.{extension}"
    else:
        given = Path(out)
        path = given.with_name(f"{stamp}-{given.name}")
    if path.exists():
        raise UsageError(f"{path} exists")
    return path
