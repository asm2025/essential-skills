"""Parsing of the timestamps that sources return (GitHub, Bitbucket, ...).

Python 3.10's `datetime.fromisoformat` rejects a `Z` suffix and any fraction that is not 3 or 6
digits, so readers normalize a source time with `parse_source_time` before they parse it.
"""

import re
from datetime import datetime, timezone

_TIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:[.,](\d+))?\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


def parse_source_time(value) -> datetime | None:
    """An aware datetime for an ISO 8601 text, or None when it is not one.

    The fraction is cut or padded to 6 digits, `Z` is UTC, `+0100` and `+01` offsets work, and a
    time with no offset is read as UTC.
    """
    if not isinstance(value, str):
        return None
    match = _TIME_RE.match(value.strip())
    if not match:
        return None
    day, clock, fraction, zone = match.groups()
    if clock.count(":") == 1:
        clock += ":00"
    fraction = f".{(fraction + '000000')[:6]}" if fraction else ""
    if zone is None or zone in ("Z", "z"):
        offset = "+00:00"
    else:
        digits = zone[1:].replace(":", "")
        offset = f"{zone[0]}{digits[:2]}:{digits[2:4] or '00'}"
    try:
        return datetime.fromisoformat(f"{day}T{clock}{fraction}{offset}")
    except ValueError:
        return None


def iso(value) -> str | None:
    """The normalized ISO 8601 text (aware, `isoformat()`) of a source time, or None."""
    moment = parse_source_time(value)
    return moment.isoformat() if moment else None


def to_utc_z(moment: datetime, fraction: bool = False) -> str:
    """`2026-12-07T05:00:00Z` (or with microseconds, as `+00:00`) for an aware datetime."""
    utc = moment.astimezone(timezone.utc)
    if fraction:
        return utc.strftime("%Y-%m-%dT%H:%M:%S.%f") + "+00:00"
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")
