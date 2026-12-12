"""Periods: a start and end per client, in that client's time zone and work week.

Day boundaries are local midnights built from wall-clock dates, so a week across a daylight-saving
change keeps its true start and end offsets. Subtracting two aware times that share one ZoneInfo
ignores the offset change; convert both to UTC to measure elapsed time.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import tzlocal

from ws.cli import RuntimeFailure, UsageError
from ws.config import WEEKDAYS

PERIOD_WORDS = (
    "today", "yesterday", "this-week", "last-week", "this-month", "last-month", "standup",
)


@dataclass(frozen=True)
class Period:
    """[start, end) as aware times in tz; workdays are the local dates in the work week."""

    start: datetime
    end: datetime
    tz: ZoneInfo
    workdays: list[date]


def week_monday(d: date) -> date:
    """The Monday of the ISO week holding d (the label date of "Wk of ...")."""
    return d - timedelta(days=d.weekday())


def client_tz(client_cfg: dict) -> ZoneInfo:
    name = client_cfg.get("timezone")
    if name is None:
        name = tzlocal.get_localzone_name()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise RuntimeFailure(
            f"unknown time zone {name!r}; use an IANA name such as America/Toronto"
        ) from exc


def _midnight(d: date, tz: ZoneInfo) -> datetime:
    """Local 00:00 of d. Where a zone skips midnight, the round trip lands on the real instant."""
    return datetime.combine(d, time(), tzinfo=tz).astimezone(timezone.utc).astimezone(tz)


def _workday_indexes(work_week: list[str]) -> set[int]:
    try:
        return {WEEKDAYS.index(name) for name in work_week}
    except ValueError as exc:
        raise UsageError(f"unknown day in work week: {work_week}") from exc


def _workdays(first: date, end: datetime, tz: ZoneInfo, indexes: set[int]) -> list[date]:
    days = []
    d = first
    while _midnight(d, tz) < end:
        if d.weekday() in indexes:
            days.append(d)
        d += timedelta(days=1)
    return days


def _local_now(now: datetime, tz: ZoneInfo) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now must be an aware datetime")
    return now.astimezone(tz)


def resolve_period(
    word: str | None,
    *,
    start: date | None,
    end: date | None,
    tz: ZoneInfo,
    work_week: list[str],
    now: datetime,
) -> Period:
    if (start is None) != (end is None):
        raise UsageError("--from and --to go together")
    if word is not None and start is not None:
        raise UsageError("give a period word or --from/--to, not both")
    if word is not None and word not in PERIOD_WORDS:
        raise UsageError(f"unknown period {word!r} (one of {', '.join(PERIOD_WORDS)})")
    indexes = _workday_indexes(work_week)
    now = _local_now(now, tz)
    today = now.date()

    if start is not None:
        if start > end:
            raise UsageError("--from must not be after --to")
        first, first_day, last = _midnight(start, tz), start, _midnight(end + timedelta(days=1), tz)
    else:
        word = word or "this-week"
        if word == "today":
            first_day, last = today, now
        elif word == "yesterday":
            first_day, last = today - timedelta(days=1), _midnight(today, tz)
        elif word in ("this-week", "last-week"):
            week_start_idx = WEEKDAYS.index(work_week[0])
            this_start = today - timedelta(days=(today.weekday() - week_start_idx) % 7)
            if word == "this-week":
                first_day, last = this_start, now
            else:
                first_day, last = this_start - timedelta(days=7), _midnight(this_start, tz)
        elif word == "this-month":
            first_day, last = today.replace(day=1), now
        elif word == "last-month":
            this_first = today.replace(day=1)
            first_day, last = (this_first - timedelta(days=1)).replace(day=1), _midnight(this_first, tz)
        else:  # standup
            first_day = today - timedelta(days=1)
            for _ in range(7):
                if first_day.weekday() in indexes:
                    break
                first_day -= timedelta(days=1)
            last = now
        first = _midnight(first_day, tz)
    return Period(first, last, tz, _workdays(first_day, last, tz, indexes))


def upcoming_window(
    now: datetime, tz: ZoneInfo, work_week: list[str], workdays_ahead: int
) -> tuple[datetime, datetime]:
    """From now to the end of the workdays_ahead-th workday after today (0: the end of today)."""
    indexes = _workday_indexes(work_week)
    now = _local_now(now, tz)
    day = now.date()
    remaining = workdays_ahead
    while remaining > 0 and indexes:
        day += timedelta(days=1)
        if day.weekday() in indexes:
            remaining -= 1
    return now, _midnight(day + timedelta(days=1), tz)
