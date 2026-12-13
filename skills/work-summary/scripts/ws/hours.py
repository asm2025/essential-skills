"""Hour estimation: from a run's items to one proposed row per client, day, and task.

Intervals come from Jira worklogs, meetings, commit sessions, and sent emails. Each client's day is
walked once over exact interval boundaries (a sweep over the sorted start and end points), and each
stretch of time goes to the covering interval with the best priority, so time is counted once.
All duration and overlap math is in UTC (a subtraction inside one ZoneInfo ignores a daylight-saving
change); only the row date and the times shown in `basis` use the client's zone.
"""

from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from fractions import Fraction
from zoneinfo import ZoneInfo

from ws.assign import normalize_title
from ws.cli import RuntimeFailure
from ws.config import HOURS_DEFAULTS
from ws.items import Item
from ws.times import parse_source_time

WORKLOG, MEETING, COMMITS, EMAIL = 1, 2, 3, 4
_MEETING_KINDS = ("meeting", "transcript")
_REPO_KINDS = ("commit", "pull_request", "review")
_ONE_US = timedelta(microseconds=1)
_DASH = "\u2013"


@dataclass
class Row:
    date: str
    client: str
    project: str | None
    task: str
    task_key: str
    proposed_hours: float
    basis: str
    final_hours: float | None = None
    items: list[str] = field(default_factory=list)
    new: bool = False
    long_day: bool = False


def order_key(date: str, client: str, task: str, task_key: str = "") -> tuple:
    """Rows are ordered by date, client, then task, ignoring case."""
    return (date, client.casefold(), task.casefold(), task_key)


def sort_key(row: Row) -> tuple:
    return order_key(row.date, row.client, row.task, row.task_key)


def task_key_for(item: Item) -> str:
    if item.refs:
        return item.refs[0]
    if item.kind in _REPO_KINDS:
        return f"repo:{item.project or 'unknown'}"
    if item.kind in _MEETING_KINDS:
        return f"meeting:{normalize_title(item.title) or 'untitled'}"
    if item.kind == "chat":
        return f"chat:{item.thread or item.id}"
    return f"email:{item.client}"


# --------------------------------------------------------------------------- intervals

@dataclass
class _Interval:
    start: datetime  # UTC
    end: datetime  # UTC
    priority: int
    key: str
    item_ids: list
    first_commit: datetime | None = None
    last_commit: datetime | None = None
    counted: timedelta = timedelta(0)

    @property
    def length(self) -> timedelta:
        return self.end - self.start


def _utc(value: str | None) -> datetime | None:
    moment = parse_source_time(value) if value else None
    return moment.astimezone(timezone.utc) if moment else None


def _local_midnight(d: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(d, time(), tzinfo=tz).astimezone(timezone.utc)


def _local_date(moment: datetime, tz: ZoneInfo) -> date:
    return moment.astimezone(tz).date()


def _split_at_midnight(interval: _Interval, tz: ZoneInfo) -> list[tuple[date, _Interval]]:
    """The interval cut at the client's local midnights, each part with its local date."""
    parts = []
    cursor = interval.start
    while cursor < interval.end:
        day = _local_date(cursor, tz)
        boundary = _local_midnight(day + timedelta(days=1), tz)
        if boundary <= cursor:  # a zone that skips midnight: never loop
            boundary = interval.end
        stop = min(interval.end, boundary)
        parts.append((day, replace(interval, start=cursor, end=stop)))
        cursor = stop
    return parts


def _sessions(commits: list, gap: timedelta, lead_in: timedelta, key: str, tz: ZoneInfo) -> list[_Interval]:
    """Commit sessions of one task: consecutive commits closer than gap, plus the lead-in.

    The lead-in never crosses into the day before the first commit (the client's local midnight).
    """
    result = []
    current: list = []
    for item, moment in sorted(commits, key=lambda pair: pair[1]):
        if current and moment - current[-1][1] >= gap:
            result.append(current)
            current = []
        current.append((item, moment))
    if current:
        result.append(current)
    intervals = []
    for session in result:
        first, last = session[0][1], session[-1][1]
        intervals.append(_Interval(
            start=max(first - lead_in, _local_midnight(_local_date(first, tz), tz)), end=last, priority=COMMITS, key=key,
            item_ids=[item.id for item, _ in session], first_commit=first, last_commit=last,
        ))
    return intervals


def _settings(hours: dict) -> dict:
    """The hours settings (settings.hours), with a default for each key that is missing."""
    merged = dict(HOURS_DEFAULTS)
    merged.update({k: v for k, v in hours.items() if k in HOURS_DEFAULTS and v is not None})
    return merged


def _build_intervals(items: list, cfg: dict, tz: ZoneInfo) -> list[_Interval]:
    """Intervals for one client's items, before the split at midnight."""
    gap = timedelta(minutes=cfg["session_gap_minutes"])
    lead_in = timedelta(minutes=cfg["session_lead_in_minutes"])
    email_len = timedelta(minutes=cfg["email_minutes"])
    out = []
    commits: dict = {}
    for item in items:
        start = _utc(item.start)
        if start is None:
            continue
        end = _utc(item.end)
        key = task_key_for(item)
        if item.kind == "jira_worklog":
            if end is not None and end > start:
                out.append(_Interval(start, end, WORKLOG, key, [item.id]))
        elif item.kind in _MEETING_KINDS:
            if end is not None and end > start:
                out.append(_Interval(start, end, MEETING, key, [item.id]))
        elif item.kind == "commit":
            commits.setdefault(key, []).append((item, start))
        elif item.kind == "email_sent":
            out.append(_Interval(start, start + email_len, EMAIL, key, [item.id]))
    for key, group in commits.items():
        out.extend(_sessions(group, gap, lead_in, key, tz))
    return out


# --------------------------------------------------------------------------- the walk

def _walk(intervals: list[_Interval]) -> None:
    """Credit every stretch of the day to the best covering interval (ties: the earlier start)."""
    points = sorted({p for iv in intervals for p in (iv.start, iv.end)})
    for left, right in zip(points, points[1:]):
        covering = [iv for iv in intervals if iv.start <= left and iv.end >= right]
        if covering:
            best = min(covering, key=lambda iv: (iv.priority, iv.start, iv.key, iv.item_ids[0]))
            best.counted += right - left


# --------------------------------------------------------------------------- rounding

def _half_up(value: Fraction) -> int:
    return int((value + Fraction(1, 2)) // 1)


def _settle(values: list[Fraction], order: list[int], target: Fraction) -> None:
    """Adjust values in place to sum to target: the difference goes to the largest row first."""
    diff = target - sum(values)
    if diff > 0:
        values[order[0]] += diff
    elif diff < 0:
        for index in order:
            take = min(values[index], -diff)
            values[index] -= take
            diff += take
            if diff == 0:
                break


# --------------------------------------------------------------------------- basis text

def _minutes(delta: timedelta) -> str:
    minutes = Fraction(delta // _ONE_US, 60_000_000)
    whole = minutes.numerator // minutes.denominator
    return f"{whole}m" if minutes == whole else f"{float(minutes):.1f}m"


def _duration(delta: timedelta) -> str:
    total = Fraction(delta // _ONE_US, 60_000_000)
    if total.denominator != 1 or total < 60:
        return _minutes(delta)
    hours, minutes = divmod(int(total), 60)
    return f"{hours}h" if minutes == 0 else f"{hours}h{minutes:02d}m"


def _clock(moment: datetime, tz: ZoneInfo) -> str:
    return moment.astimezone(tz).strftime("%H:%M")


def _counted_note(full: timedelta, counted: timedelta) -> str:
    return f" ({_minutes(counted)} counted)" if counted < full else ""


def _basis(pieces: list[_Interval], tz: ZoneInfo) -> str:
    parts = []
    for priority in (WORKLOG, MEETING, COMMITS, EMAIL):
        group = [p for p in pieces if p.priority == priority]
        if priority == EMAIL:  # an email absorbed by other work adds nothing to say
            group = [p for p in group if p.counted > timedelta(0)]
        if not group:
            continue
        full = sum((p.length for p in group), timedelta(0))
        counted = sum((p.counted for p in group), timedelta(0))
        if priority == WORKLOG:
            text = f"Jira worklog {_duration(full)}"
        elif priority == MEETING:
            text = f"meeting {_minutes(full)}"
        elif priority == COMMITS:
            spans = []
            for p in sorted(group, key=lambda p: p.start):
                shown_start = max(p.first_commit, p.start)
                shown_end = min(p.last_commit, p.end)
                if shown_end < shown_start:
                    shown_start, shown_end = p.start, p.end
                a, b = _clock(shown_start, tz), _clock(shown_end, tz)
                spans.append(a if a == b else f"{a}{_DASH}{b}")
            text = f"commits {', '.join(spans)}, estimated"
        else:
            each = group[0].length
            text = f"emails {len(group)}\u00d7{_minutes(each)}"
        parts.append(text + _counted_note(full, counted))
    return "; ".join(parts)


# --------------------------------------------------------------------------- estimate

def _task_text(key: str, group_items: list) -> str:
    if key.startswith("repo:"):
        return next((i.project for i in group_items if i.project), key[5:])
    if key.startswith("email:"):
        return "Email"
    if key.startswith("meeting:"):
        first = next((i for i in group_items if i.kind in _MEETING_KINDS), group_items[0])
        return first.title
    jira = [i for i in group_items if i.kind in ("jira_issue", "jira_worklog")]
    title = (jira or group_items)[0].title
    return title if title.startswith(key) else f"{key}: {title}"


def estimate(
    items: list,
    settings: dict,  # the settings.hours object of the config
    tz_by_client: dict,
    now: datetime | None = None,
    period_by_client: dict | None = None,
) -> list[Row]:
    cfg = _settings(settings)
    step = Fraction(str(cfg["round_to_hours"]))
    step_us = step * 3_600_000_000
    long_day = Fraction(str(cfg["long_day_hours"]))

    by_client: dict = {}
    now_utc = now.astimezone(timezone.utc) if now is not None else None
    for item in items:
        if "upcoming" in item.flags or item.client is None:
            continue
        start = _utc(item.start)
        if start is None or (now_utc is not None and start > now_utc):
            continue
        if now_utc is not None and item.kind in _MEETING_KINDS:
            end = _utc(item.end)
            if end is not None and end > now_utc:  # in progress: it counts only up to now
                item = replace(item, end=now_utc.isoformat())
        by_client.setdefault(item.client, []).append(item)

    rows: list[Row] = []
    for client, client_items in by_client.items():
        tz = tz_by_client.get(client)
        if tz is None:
            raise RuntimeFailure(f"no time zone known for client {client!r}")
        period = (period_by_client or {}).get(client)
        rows.extend(_client_rows(client, client_items, cfg, tz, step_us, step, long_day, period))
    rows.sort(key=sort_key)
    return rows


def _client_rows(client, items, cfg, tz, step_us, step, long_day, period=None) -> list[Row]:
    # Items per (local date, task key), for the item ids and the task text.
    groups: dict = {}
    for item in sorted(items, key=lambda i: _utc(i.start)):
        key = task_key_for(item)
        if key.startswith("email:") and item.kind != "email_sent":
            continue
        groups.setdefault((_local_date(_utc(item.start), tz), key), []).append(item)

    # Intervals, split at local midnights, per day.
    days: dict = {}
    bounds = tuple(moment.astimezone(timezone.utc) for moment in period) if period else None
    for interval in _build_intervals(items, cfg, tz):
        for day, piece in _split_at_midnight(interval, tz):
            if bounds is not None:  # only the part inside the client's period counts
                piece = replace(piece, start=max(piece.start, bounds[0]), end=min(piece.end, bounds[1]))
                if piece.start >= piece.end:
                    continue
            days.setdefault(day, []).append(piece)

    rows = []
    for day in sorted(days):
        pieces = days[day]
        worklog_keys = {p.key for p in pieces if p.priority == WORKLOG}
        pieces = [p for p in pieces if p.key not in worklog_keys or p.priority == WORKLOG]
        _walk(pieces)
        by_task: dict = {}
        for piece in pieces:
            by_task.setdefault(piece.key, []).append(piece)
        counted = {key: sum((p.counted for p in group), timedelta(0)) for key, group in by_task.items()}
        day_us = sum(c // _ONE_US for c in counted.values())
        day_units = _half_up(Fraction(day_us) / step_us)
        if day_units == 0:
            continue
        keys = sorted(by_task, key=lambda k: (-counted[k], k))
        units = [Fraction(_half_up(Fraction(counted[k] // _ONE_US) / step_us)) for k in keys]
        _settle(units, list(range(len(keys))), Fraction(day_units))
        is_long = day_units * step > long_day
        for key, unit in zip(keys, units):
            if unit == 0:
                continue
            group_items = list(groups.get((day, key), []))
            ids = [i.id for i in group_items]
            for piece in by_task[key]:
                ids += [i for i in piece.item_ids if i not in ids]
            text_items = group_items or [i for i in items if i.id in ids]
            project = next((i.project for i in text_items if i.project), None)
            rows.append(Row(
                date=day.isoformat(), client=client, project=project,
                task=_task_text(key, text_items), task_key=key,
                proposed_hours=float(unit * step), basis=_basis(by_task[key], tz),
                items=ids, long_day=is_long,
            ))
    return rows


# --------------------------------------------------------------------------- spreading a total

def spread_total(rows: list, total: float, step: float) -> None:
    """Set final_hours in proportion to proposed_hours, rounded to step, summing to total exactly."""
    if not rows:
        return
    step_f = Fraction(str(step))
    target = Fraction(str(total))
    weights = [Fraction(str(r.proposed_hours)) for r in rows]
    weight_sum = sum(weights)
    if weight_sum == 0:
        weights, weight_sum = [Fraction(1)] * len(rows), Fraction(len(rows))
    raw = [target * w / weight_sum for w in weights]
    finals = [Fraction(_half_up(value / step_f)) * step_f for value in raw]
    order = sorted(range(len(rows)), key=lambda i: (-raw[i], i))
    _settle(finals, order, target)
    for row, value in zip(rows, finals):
        row.final_hours = float(value)
