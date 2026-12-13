"""The item schema: every source becomes items of one shape, stored as JSON lines."""

import json
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ws.cli import RuntimeFailure
from ws.fsutil import write_text_atomic
from ws.period import Period

KINDS = (
    "commit", "pull_request", "review", "email_sent", "email_received",
    "meeting", "chat", "jira_issue", "jira_worklog", "transcript",
)
FLAGS = ("important", "flagged", "action_item", "multi_client", "upcoming")

_REF_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_ADDRESS_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+$")
_ANGLE_RE = re.compile(r"<([^<>]*)>\s*$")


class ItemError(RuntimeFailure):
    """An item does not match the schema."""


@dataclass
class Item:
    id: str
    source: str
    kind: str
    start: str
    end: str | None
    title: str
    detail: str = ""
    client: str | None = None
    project: str | None = None
    link: str | None = None
    people: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    thread: str | None = None
    sources: list[str] = field(default_factory=list)


_FIELDS = [f.name for f in fields(Item)]
_REQUIRED = ("id", "source", "kind", "start", "title")
_STR_FIELDS = ("id", "source", "kind", "start", "title", "detail")
_OPT_STR_FIELDS = ("end", "client", "project", "link", "thread")
_LIST_FIELDS = ("people", "refs", "flags", "sources")


def extract_refs(*texts: str) -> list[str]:
    """Issue keys (PMNV-33) found in the texts, deduplicated, in order of appearance."""
    seen: dict[str, None] = {}
    for text in texts:
        for ref in _REF_RE.findall(text or ""):
            seen.setdefault(ref, None)
    return list(seen)


def bare_address(s: str) -> str | None:
    """`"Name" <a@b.c>` -> `a@b.c`, lowercased; a string that is not an SMTP address -> None."""
    if not isinstance(s, str):
        return None
    text = s.strip()
    match = _ANGLE_RE.search(text)
    if match:
        text = match.group(1).strip()
    if text.lower().startswith("mailto:"):
        text = text[7:]
    text = text.strip().lower()
    return text if _ADDRESS_RE.match(text) else None


def _parse_time(value: str, name: str) -> datetime:
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ItemError(f"{name} is not an ISO 8601 time: {value!r}") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ItemError(f"{name} has no UTC offset: {value!r}")
    return parsed


def item_from_dict(d: dict) -> Item:
    if not isinstance(d, dict):
        raise ItemError(f"an item must be a JSON object, got {type(d).__name__}")
    unknown = sorted(set(d) - set(_FIELDS))
    if unknown:
        raise ItemError(f"unknown item key(s): {', '.join(unknown)}")
    missing = [k for k in _REQUIRED if k not in d]
    if missing:
        raise ItemError(f"missing item key(s): {', '.join(missing)}")
    data: dict[str, Any] = {}
    for name in _STR_FIELDS:
        if name in d:
            if not isinstance(d[name], str):
                raise ItemError(f"{name} must be a string")
            data[name] = d[name]
    for name in _OPT_STR_FIELDS:
        value = d.get(name)
        if value is not None and not isinstance(value, str):
            raise ItemError(f"{name} must be a string or null")
        data[name] = value
    for name in _LIST_FIELDS:
        value = d.get(name, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ItemError(f"{name} must be a list of strings")
        data[name] = list(value)
    if data["kind"] not in KINDS:
        raise ItemError(f"unknown kind {data['kind']!r} (one of {', '.join(KINDS)})")
    for flag in data["flags"]:
        if flag not in FLAGS:
            raise ItemError(f"unknown flag {flag!r} (one of {', '.join(FLAGS)})")
    _parse_time(data["start"], "start")
    if data["end"] is not None:
        _parse_time(data["end"], "end")
    people = []
    for person in data["people"]:
        address = bare_address(person)
        if address is None:
            raise ItemError(f"people holds a value that is not an SMTP address: {person!r}")
        people.append(address)
    data["people"] = people
    return Item(**data)


def read_items(path: Path) -> list[Item]:
    items = []
    not_utf8 = f"cannot read {path}: the file is not UTF-8 text (a PowerShell redirect writes UTF-16); save it as UTF-8"
    try:
        text = Path(path).read_text(encoding="utf-8-sig")  # a UTF-8 byte order mark is fine
    except UnicodeDecodeError:
        raise ItemError(not_utf8) from None
    except OSError as exc:
        raise ItemError(f"cannot read {path}: {exc}") from exc
    if "\x00" in text:  # UTF-16 without a byte order mark decodes as UTF-8 with NULs in it
        raise ItemError(not_utf8)
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            items.append(item_from_dict(json.loads(line)))
        except json.JSONDecodeError as exc:
            raise ItemError(f"{path} line {number}: not valid JSON ({exc.msg})") from None
        except ItemError as exc:
            raise ItemError(f"{path} line {number}: {exc}") from None
    return items


def items_to_text(items: Iterable[Item]) -> str:
    """The items as JSON lines (one object per line, each ending in a newline)."""
    return "".join(json.dumps(asdict(item), ensure_ascii=False) + "\n" for item in items)


def write_items(path: Path, items: Iterable[Item]) -> int:
    path = Path(path)
    items = list(items)
    try:
        write_text_atomic(path, items_to_text(items), what=str(path))
    except RuntimeFailure as exc:
        raise ItemError(str(exc)) from exc
    return len(items)


def in_period(item: Item, period: Period) -> bool:
    """True when the item's start falls in [period.start, period.end)."""
    start = _parse_time(item.start, "start").astimezone(timezone.utc)
    return (
        period.start.astimezone(timezone.utc) <= start < period.end.astimezone(timezone.utc)
    )
