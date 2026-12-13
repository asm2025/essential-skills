"""Atomic file writes: a temp file in the target folder, then os.replace.

A failure at any step leaves the target as it was and removes the temp file.
`replace_via_temp` is the variant for outputs written from a temp file (a workbook, a CSV, `.md` text)
and the one that reports a locked or read-only target.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable

from ws.cli import RuntimeFailure


def write_text_atomic(path: Path, text: str, *, what: str) -> None:
    """Write text (UTF-8, LF line ends) to path. An OSError becomes `cannot write <what>: ...`."""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise RuntimeFailure(f"cannot write {what}: {exc}") from exc


def write_json_atomic(path: Path, data: Any, *, what: str) -> None:
    """Write data as indented JSON (non-ASCII kept, one trailing newline), atomically."""
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    write_text_atomic(path, text, what=what)


def replace_via_temp(path: Path, fill: Callable[[Path], None]) -> None:
    """Make `fill(temp)` write the new file at `<path>.tmp-<pid>`, then `os.replace` it onto path.

    An existing target is checked with `os.access` first: on Linux and macOS `os.replace` succeeds
    onto a read-only file, so only the check catches it. That check failing, or a PermissionError
    from the replace (Excel's lock on Windows), becomes `<path> is open in another program or
    read-only`. The temp file never outlives the call, and the target is never half-written.
    """
    path = Path(path)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not os.access(path, os.W_OK):
            raise PermissionError(13, "not writable", str(path))
        try:
            fill(tmp)
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
    except PermissionError as exc:
        if not os.access(path.parent, os.W_OK):
            raise RuntimeFailure(f"cannot write {path}: the folder {path.parent} is not writable ({exc.strerror or exc})") from exc
        if path.exists():
            raise RuntimeFailure(f"{path} is open in another program or read-only") from exc
        raise RuntimeFailure(f"cannot write {path}: {exc}") from exc
    except OSError as exc:
        raise RuntimeFailure(f"cannot write {path}: {exc}") from exc
