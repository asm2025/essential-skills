"""The transcript folder reader: meeting transcripts and notes saved as files in a client's folders.

Each configured `transcript-folder` is one target; only its top level is read (no recursion).
`.txt`, `.md`, `.vtt`, `.srt`, and `.docx` files become `transcript` items; other files are ignored.
A file that cannot be parsed is skipped, not fatal: the folder still yields the other files.

Importing this module never imports `msal` (the transcript text helpers are stdlib-only), and
`python-docx` is imported only when a `.docx` file is read.
"""

import codecs
import hashlib
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from functools import partial
from pathlib import Path

from ws.items import Item, bare_address, extract_refs, in_period
from ws.period import Period, client_tz
from ws.sources.base import RunContext, SourceState, TargetIterator, TargetUnavailable
from ws.transcript_text import last_cue_end, srt_to_text, vtt_to_text

SUPPORTED = (".txt", ".md", ".vtt", ".srt", ".docx")
DETAIL_LIMIT = 2000

# A date, optionally followed by a time: `2026-12-08 1430`, `2026-12-08_14-30`, `2026-12-08T0905`.
_NAME_DATE_RE = re.compile(
    r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)(?:[ _T-](\d{2})-?(\d{2})(?!\d))?"
)
_TITLE_EDGE = " _-.\t"


class TranscriptError(Exception):
    """A transcript file could not be read or parsed."""


@dataclass
class TranscriptRecord:
    title: str
    start: datetime
    end: datetime | None = None
    speakers: list[str] = field(default_factory=list)
    text: str = ""


def configured(client_cfg: dict) -> bool:
    return bool(client_cfg.get("transcript_folders"))


def _date_from_name(stem: str, local_tz: tzinfo) -> tuple[datetime, str] | None:
    """The start a file name carries and the name without it, or None when it has no valid date.

    A time that is not a real time (`2575`) is not used, but the date still is.
    """
    for match in _NAME_DATE_RE.finditer(stem):
        year, month, day, hour, minute = match.groups()
        try:
            start = datetime(int(year), int(month), int(day), tzinfo=local_tz)
        except ValueError:
            continue
        removed = match.group(0)
        if hour is not None:
            try:
                start = start.replace(hour=int(hour), minute=int(minute))
            except ValueError:
                removed = f"{year}-{month}-{day}"
        return start, stem[: match.start()] + " " + stem[match.start() + len(removed):]
    return None


def _title(remainder: str, stem: str) -> str:
    title = " ".join(remainder.split()).strip(_TITLE_EDGE)
    return title or stem


def _read_text(path: Path) -> str:
    """The file's text: UTF-32 or UTF-16 when it starts with that BOM, else UTF-8 (invalid bytes replaced).

    The UTF-32 little-endian BOM (`FF FE 00 00`) starts with the UTF-16 little-endian one, so it is
    checked first.
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise TranscriptError(f"cannot read {path.name}: {exc}") from exc
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        text = data.decode("utf-32", errors="replace")
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _docx(path: Path) -> tuple[str, datetime | None]:
    """The text of a `.docx` (paragraphs, then table rows) and its `created` property."""
    from docx import Document  # lazy: only a `.docx` file needs it

    try:
        document = Document(str(path))
        lines = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
        created = document.core_properties.created
    except Exception as exc:  # python-docx raises many types for a file that is not a .docx
        raise TranscriptError(f"cannot parse {path.name}: {exc}") from exc
    return "\n".join(lines), created


def parse_transcript_file(path: Path, local_tz: tzinfo) -> TranscriptRecord:
    """Title, start, end, speakers, and text of one transcript file.

    The start comes from the file name (a name-dated time is in `local_tz`), then the `.docx`
    `created` property (UTC when it has no zone), then the modified time. The end is the start plus
    the last cue's end for `.vtt` and `.srt`. Raises TranscriptError when the file cannot be read.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    end_offset = None
    speakers: list[str] = []
    created = None
    if suffix == ".docx":
        text, created = _docx(path)
    else:
        raw = _read_text(path)
        if suffix == ".vtt":
            text, speakers = vtt_to_text(raw)
            end_offset = last_cue_end(raw)
        elif suffix == ".srt":
            text, speakers = srt_to_text(raw)
            end_offset = last_cue_end(raw)
        else:
            text = raw.strip()
    dated = _date_from_name(path.stem, local_tz)
    if dated is not None:
        start, remainder = dated
        title = _title(remainder, path.stem)
    else:
        title = _title(path.stem, path.stem)
        if created is not None:
            start = created if created.tzinfo else created.replace(tzinfo=timezone.utc)
        else:
            try:
                modified = path.stat().st_mtime
            except OSError as exc:
                raise TranscriptError(f"cannot read {path.name}: {exc}") from exc
            start = datetime.fromtimestamp(modified, tz=timezone.utc).astimezone(local_tz)
    end = None
    if end_offset is not None:  # elapsed time, so add in UTC (a wall-clock sum ignores DST)
        end = (start.astimezone(timezone.utc) + end_offset).astimezone(start.tzinfo)
    return TranscriptRecord(title=title, start=start, end=end, speakers=speakers, text=text)


def _detail(record: TranscriptRecord, deep: bool) -> str:
    parts = []
    if record.speakers:
        parts.append("Speakers: " + ", ".join(record.speakers))
    if record.text:
        parts.append(record.text)
    detail = "\n".join(parts)
    if deep or len(detail) <= DETAIL_LIMIT:
        return detail
    return detail[: DETAIL_LIMIT - 1].rstrip() + "…"


def _folder_key(folder: str) -> str:
    """Eight hex characters naming a folder (from its resolved path), to keep item ids apart."""
    resolved = Path(folder).expanduser().resolve().as_posix()
    return hashlib.sha1(resolved.encode("utf-8")).hexdigest()[:8]


def _item(path: Path, record: TranscriptRecord, client: str, key: str, deep: bool) -> Item:
    people = [a for a in (bare_address(s) for s in record.speakers) if a]
    return Item(
        id=f"transcripts:{client}:{key}:{path.name}",
        source="transcripts",
        kind="transcript",
        start=record.start.isoformat(),
        end=record.end.isoformat() if record.end is not None else None,
        title=record.title,
        detail=_detail(record, deep),
        client=client,
        link=path.resolve().as_uri(),
        people=list(dict.fromkeys(people)),
        refs=extract_refs(record.title),
    )


@dataclass
class FolderRead:
    """What reading one folder gave: its items, the files skipped, and whether python-docx is missing."""

    items: list[Item]
    skipped: int = 0
    docx_missing: bool = False


def _outside_by_name(path: Path, period: Period, local_tz: tzinfo) -> bool:
    """True when the date in the file name puts it clearly (over a day) outside the period."""
    dated = _date_from_name(path.stem, local_tz)
    if dated is None:
        return False
    start = dated[0].astimezone(timezone.utc)
    margin = timedelta(days=1)
    return start < period.start.astimezone(timezone.utc) - margin or start >= (
        period.end.astimezone(timezone.utc) + margin
    )


def read_folder(
    client: str, folder: str, period: Period, local_tz: tzinfo, deep: bool
) -> FolderRead:
    """The transcript items of one folder's top level that start in the period.

    A file that cannot be parsed is counted in `skipped`; when python-docx is missing every `.docx`
    is counted that way and `docx_missing` is set. A file whose name date is clearly outside the
    period is not parsed. Raises TargetUnavailable for a missing folder.
    """
    root = Path(folder).expanduser()
    if not root.is_dir():
        raise TargetUnavailable(folder, "folder not found")
    try:
        files = sorted(
            (p for p in root.iterdir() if p.suffix.lower() in SUPPORTED and p.is_file()),
            key=lambda p: p.name,
        )
    except OSError as exc:
        raise TargetUnavailable(folder, f"cannot read folder: {exc}") from exc
    key = _folder_key(folder)
    result = FolderRead([])
    for path in files:
        if _outside_by_name(path, period, local_tz):
            continue
        try:
            record = parse_transcript_file(path, local_tz)
        except TranscriptError:
            result.skipped += 1
            continue
        except ImportError:
            result.skipped += 1
            result.docx_missing = True
            continue
        item = _item(path, record, client, key, deep)
        if in_period(item, period):
            result.items.append(item)
    result.items.sort(key=lambda i: (i.start, i.id))
    return result


def _job(client: str, folder: str, period: Period, local_tz: tzinfo, deep: bool) -> list[Item]:
    result = read_folder(client, folder, period, local_tz, deep)
    if result.skipped:
        reason = " (python-docx is not installed)" if result.docx_missing else ""
        print(
            f"WARNING: skipped {result.skipped} unreadable transcript file(s) in {folder}{reason}",
            file=sys.stderr,
        )
    return result.items


def probe(cfg: dict, client: str, client_cfg: dict) -> list[SourceState]:
    """Ready for each configured folder that exists. No file is read."""
    return [
        SourceState("transcripts", client, folder, "ok")
        if Path(folder).expanduser().is_dir()
        else SourceState("transcripts", client, folder, "skipped", 0, "folder not found")
        for folder in client_cfg.get("transcript_folders") or []
        if isinstance(folder, str) and folder.strip()
    ]


def collect_transcripts(
    cfg: dict, client: str, client_cfg: dict, period: Period, ctx: RunContext
) -> TargetIterator:
    local_tz = client_tz(client_cfg)
    return TargetIterator(
        (folder, partial(_job, client, folder, period, local_tz, ctx.deep))
        for folder in client_cfg.get("transcript_folders") or []
        if isinstance(folder, str) and folder.strip()
    )
