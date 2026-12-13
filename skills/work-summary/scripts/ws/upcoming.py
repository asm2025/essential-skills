"""The `upcoming` flag: a meeting that starts after the run began has not happened yet."""

from dataclasses import replace
from datetime import datetime

from ws.times import parse_source_time


def flag_upcoming(items: list, now: datetime) -> list:
    """Items with the `upcoming` flag added to every meeting that starts after `now`.

    Done here, once, whatever the reader did: a period that runs to today or later (`--to`) reads
    events that have not happened yet, and they must never count as work done or as "done".
    """
    out = []
    for item in items:
        start = parse_source_time(item.start)
        if item.kind == "meeting" and "upcoming" not in item.flags and start is not None and start > now:
            item = replace(item, flags=[*item.flags, "upcoming"])
        out.append(item)
    return out
