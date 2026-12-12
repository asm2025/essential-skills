"""Atomic file writes: a temp file in the target folder, then os.replace.

A failure at any step leaves the target as it was and removes the temp file.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Any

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
