"""The `upcoming` flag: an item ahead of the run is not work done, never counts hours, and is never merged.

The flag started as the mark of a meeting that has not happened yet and now covers every item ahead of
the run: events in the look-ahead window, open Jira issues nothing in the period touched, and open
pull requests waiting on the owner. `flag_upcoming` here still flags only meetings; the readers (open
pull requests) and the agent (open Jira issues) set the flag on the other items themselves.
"""

from dataclasses import replace
from datetime import datetime

from ws.times import parse_source_time


def flag_upcoming(items: list, now: datetime) -> list:
    """Items with the `upcoming` flag added to every meeting that starts after `now`.

    Only meetings are flagged here. An `upcoming` item is ahead of the run: it is not work done, never
    counts hours, and is never merged. Items of other kinds that are ahead of the run already carry
    the flag from their reader or from the agent, and are returned unchanged.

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
