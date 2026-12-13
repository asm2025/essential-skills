"""What a report entry says about the items it cites: their date, sources, and link.

Shared by the table writers (`ws.render_table`) and the saved layouts (`ws.targets`).
"""

from ws.times import parse_source_time


def entry_date(entry: dict, items_by_id: dict, fallback: str, zone=None) -> str:
    """The date of the earliest item of the entry (`YYYY-MM-DD`), else `fallback`.

    Item starts are compared as instants. With a `zone` (the client's time zone from run.json) the
    date is that of the instant in the zone; without one, the date as written in the item's own offset.
    """
    moments = []
    for item_id in entry.get("items") or []:
        item = items_by_id.get(item_id)
        moment = parse_source_time(item.start) if item is not None else None
        if moment is not None:
            moments.append(moment)
    if not moments:
        return fallback
    earliest = min(moments)
    return (earliest.astimezone(zone) if zone is not None else earliest).date().isoformat()


def entry_sources(entry: dict, items_by_id: dict) -> list:
    """The source names of the entry's items (each `item.sources` value up to its first `:`), each once, in order."""
    found: dict = {}
    for item_id in entry.get("items") or []:
        item = items_by_id.get(item_id)
        if item is not None:
            for source in item.sources or [item.source]:
                found.setdefault(source.split(":", 1)[0], None)
    return list(found)


def entry_link(entry: dict, items_by_id: dict) -> str:
    """The entry's link, else the first item link."""
    if entry.get("link"):
        return entry["link"]
    for item_id in entry.get("items") or []:
        item = items_by_id.get(item_id)
        if item is not None and item.link:
            return item.link
    return ""
