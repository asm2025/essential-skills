"""Client assignment, duplicate-meeting merge, and the audience filter.

This is the privacy gate of the skill: after `select_items`, `report` and `hours` hold only items of
the clients the run is for, and nothing else. Addresses in `Item.people` are already bare lowercased
SMTP addresses (`ws.items`), so every comparison here is case-insensitive by construction.
"""

import fnmatch
import re
from dataclasses import replace
from datetime import timezone

from ws.cli import UsageError
from ws.items import Item, bare_address
from ws.times import parse_source_time

MERGE_KINDS = ("meeting", "transcript")
CALENDAR_SOURCES = ("outlook-desktop", "graph", "m365-connector")
LEVEL_EXCLUDED = {"summary": {"email_sent", "email_received", "meeting", "chat", "transcript"}}

_PUNCT_RE = re.compile(r"[^\w\s]|_")
_SPACE_RE = re.compile(r"\s+")


# --------------------------------------------------------------------------- helpers

def _clients(cfg: dict) -> dict:
    clients = cfg.get("clients")
    return clients if isinstance(clients, dict) else {}


def _people(item: Item) -> list:
    """The item's people as bare lowercased addresses (item_from_dict already guarantees it)."""
    return [bare_address(p) or p.strip().lower() for p in item.people]


def _domain_of(address: str) -> str:
    return address.rpartition("@")[2].lower()


def _client_domains(client: dict) -> set:
    return {d.strip().lower().lstrip("@") for d in client.get("domains") or [] if isinstance(d, str) and d.strip()}


def own_addresses(clients: dict) -> set:
    """The owner's own addresses: every client's author emails and every mailbox address."""
    own = set()
    for client in clients.values():
        if not isinstance(client, dict):
            continue
        for email in client.get("author_emails") or []:
            address = bare_address(email) if isinstance(email, str) else None
            if address:
                own.add(address)
        for mailbox in client.get("mailboxes") or []:
            address = bare_address(mailbox.get("address", "")) if isinstance(mailbox, dict) else None
            if address:
                own.add(address)
    return own


def _matched_clients(item: Item, clients: dict, own: set) -> set:
    """The clients whose domains appear among the item's people, ignoring the owner's addresses."""
    domains = {_domain_of(p) for p in _people(item) if p not in own}
    return {
        name for name, client in clients.items()
        if isinstance(client, dict) and domains & _client_domains(client)
    }


def _with_flag(item: Item, flag: str) -> Item:
    if flag in item.flags:
        return item
    return replace(item, flags=[*item.flags, flag])


def _norm_path(text: str) -> str:
    return text.replace("\\", "/").casefold()


def configured_repo_paths(cfg: dict) -> dict:
    """Repo name -> the configured paths of every repo with that name, across all clients."""
    out: dict = {}
    for client in _clients(cfg).values():
        if not isinstance(client, dict):
            continue
        for repo in client.get("repos") or []:
            if isinstance(repo, dict) and repo.get("name") and repo.get("path"):
                out.setdefault(repo["name"], []).append(repo["path"])
    return out


# --------------------------------------------------------------------------- rules and domains

def rule_matches(rule: dict, item: Item, repo_paths: dict | None = None) -> bool:
    """True when every key of the rule's `match` holds for the item.

    `repo_paths` maps a repo name to its configured path (or a list of paths, when several clients
    use one name); without it a `repo_path` key never matches. A name with several different paths
    matches only when the pattern matches all of them.
    """
    match = rule.get("match")
    if not isinstance(match, dict) or not match:
        return False
    for key, value in match.items():
        if not isinstance(value, str) or not value.strip():
            return False
        if key == "meeting_title":
            ok = item.kind in MERGE_KINDS and value.casefold() in item.title.casefold()
        elif key == "email_subject":
            ok = item.kind.startswith("email_") and value.casefold() in item.title.casefold()
        elif key == "attendee":
            wanted = value.strip().lower()
            if wanted.startswith("@"):
                ok = any(_domain_of(p) == wanted[1:] for p in _people(item))
            else:
                ok = (bare_address(wanted) or wanted) in _people(item)
        elif key == "repo_path":
            paths = (repo_paths or {}).get(item.project or "")
            if isinstance(paths, str):
                paths = [paths]
            pattern = _norm_path(value.strip())
            ok = bool(paths) and all(fnmatch.fnmatchcase(_norm_path(p), pattern) for p in paths)
        else:
            ok = False
        if not ok:
            return False
    return True


def client_by_domains(item: Item, clients: dict) -> tuple:
    """(client, multi): the one client whose domains match the people, or (None, True) for two or more."""
    matched = _matched_clients(item, clients, own_addresses(clients))
    if len(matched) == 1:
        return next(iter(matched)), False
    return None, len(matched) > 1


def assign_clients(items: list, cfg: dict) -> list:
    """Place every item with a client. Returns new items; the input is not changed."""
    clients = _clients(cfg)
    own = own_addresses(clients)
    paths = configured_repo_paths(cfg)
    rules = [r for r in cfg.get("rules") or [] if isinstance(r, dict) and r.get("client") in clients]

    def flag_other_clients(item: Item) -> Item:
        # A calendar meeting that also has another client's people keeps its client but is flagged.
        if item.kind == "meeting" and (_matched_clients(item, clients, own) - {item.client}):
            return _with_flag(item, "multi_client")
        return item

    out = []
    for item in items:
        if item.client == "":
            item = replace(item, client=None)
        if item.client:
            out.append(flag_other_clients(item))
            continue
        rule = next((r for r in rules if rule_matches(r, item, paths)), None)
        if rule:
            out.append(flag_other_clients(replace(item, client=rule["client"])))
            continue
        client, multi = client_by_domains(item, clients)
        if client:
            out.append(replace(item, client=client))
        elif multi:
            out.append(_with_flag(item, "multi_client"))
        else:
            out.append(item)
    return out


def apply_default_client(items: list, cfg: dict) -> list:
    """Give `settings.default_client` to every item still unassigned. Returns new items; the input is not changed.

    Run it after the first `merge_meetings`, so a recording that belongs to one client's meeting has
    already joined it. An item flagged `multi_client` never gets the default client, and neither does a
    mergeable item linked to such an item through a chain of same-meeting matches among the unassigned
    mergeable items (the recording of a joint meeting, and a recording of that recording): it gets the
    `multi_client` flag instead.
    """
    clients = _clients(cfg)
    default = (cfg.get("settings") or {}).get("default_client")
    if default not in clients:
        return list(items)
    own = own_addresses(clients)
    loose = [n for n, i in enumerate(items) if not i.client and _mergeable(i)]
    linked = {n for n in loose if "multi_client" in items[n].flags}
    frontier = list(linked)
    while frontier:
        current = items[frontier.pop()]
        for n in loose:
            if n not in linked and _same_meeting(items[n], current, own):
                linked.add(n)
                frontier.append(n)
    out = []
    for n, item in enumerate(items):
        if item.client or "multi_client" in item.flags:
            out.append(item)
        elif n in linked:
            out.append(_with_flag(item, "multi_client"))
        else:
            out.append(replace(item, client=default))
    return out


# --------------------------------------------------------------------------- meeting merge

def normalize_title(title: str) -> str:
    return _SPACE_RE.sub(" ", _PUNCT_RE.sub("", title.casefold())).strip()


def _span(item: Item):
    """(start, end) in UTC, or None when the item cannot be merged (no usable end)."""
    start = parse_source_time(item.start)
    end = parse_source_time(item.end) if item.end else None
    if start is None or end is None:
        return None
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    return (start, end) if end > start else None


def _mergeable(item: Item) -> bool:
    return item.kind in MERGE_KINDS and "upcoming" not in item.flags and _span(item) is not None


def _overlap_seconds(a: Item, b: Item) -> float:
    (a0, a1), (b0, b1) = _span(a), _span(b)
    return (min(a1, b1) - max(a0, b0)).total_seconds()


def _same_meeting(a: Item, b: Item, own: set) -> bool:
    overlap = _overlap_seconds(a, b)
    if overlap <= 0:
        return False
    shorter = min((e - s).total_seconds() for s, e in (_span(a), _span(b)))
    if overlap * 2 < shorter:
        return False
    title = normalize_title(a.title)
    if title and title == normalize_title(b.title):
        return True
    return bool((set(_people(a)) & set(_people(b))) - own)


def _is_calendar(item: Item) -> bool:
    return item.kind == "meeting" and item.source in CALENDAR_SOURCES


def _union(*lists) -> list:
    seen: dict = {}
    for values in lists:
        for value in values:
            seen.setdefault(value, None)
    return list(seen)


def _merge_group(group: list) -> Item:
    """Merge two or more items of one meeting into the base item (the calendar's when present)."""
    base = next((i for i in group if _is_calendar(i)), None) \
        or next((i for i in group if i.kind == "meeting"), None) or group[0]
    ordered = [base] + [i for i in group if i is not base]
    # Detail order: notetaker and transcript-file sources, then transcripts from any source, then calendar items.
    notetakers = [i for i in ordered if i.source not in CALENDAR_SOURCES]
    transcripts = [i for i in ordered if i.source in CALENDAR_SOURCES and i.kind == "transcript"]
    calendars = [i for i in ordered if i.source in CALENDAR_SOURCES and i.kind != "transcript"]
    detail = next((i.detail for i in notetakers + transcripts + calendars if i.detail.strip()), "")
    link = next((i.link for i in ordered if i.link), None)
    extra_links = _union([i.link for i in ordered if i.link and i.link != link])
    if extra_links:
        detail = (detail + "\n\n" if detail else "") + "Links:\n" + "\n".join(f"- {u}" for u in extra_links)
    sources = _union(*([f"{i.source}:{i.id}"] if not i.sources else i.sources for i in ordered))
    return replace(
        base,
        detail=detail,
        link=link,
        people=_union(*(i.people for i in ordered)),
        refs=_union(*(i.refs for i in ordered)),
        flags=_union(*(i.flags for i in ordered)),
        project=next((i.project for i in ordered if i.project), None),
        thread=next((i.thread for i in ordered if i.thread), None),
        sources=sources,
    )


def _jira_projects(client: dict) -> set:
    """The Jira project keys a client reads (uppercase). A site with no `projects` lists none."""
    keys = set()
    for jira in client.get("jira") or []:
        if isinstance(jira, dict):
            keys.update(p.strip().upper() for p in jira.get("projects") or [] if isinstance(p, str) and p.strip())
    return keys


def _foreign_addresses(client_name: str, clients: dict) -> tuple:
    """(domains, addresses) that belong to the clients other than `client_name`."""
    domains, addresses = set(), set()
    for name, client in clients.items():
        if name == client_name or not isinstance(client, dict):
            continue
        domains |= _client_domains(client)
        addresses |= own_addresses({name: client})
    mine = own_addresses({client_name: clients.get(client_name) or {}})
    return domains - _client_domains(clients.get(client_name) or {}), addresses - mine


def _for_client(item: Item, client_name: str, base: Item, clients: dict) -> Item:
    """An unassigned item reduced to what may join client `client_name`'s meeting.

    Its Jira keys stay only when the base meeting has them or they belong to one of the client's Jira
    projects; its people stay unless their domain or address belongs to another client; its project is
    dropped. The summary text, links, and flags stay.
    """
    own_projects = _jira_projects(clients.get(client_name) or {})
    domains, addresses = _foreign_addresses(client_name, clients)
    refs = [r for r in item.refs if r in base.refs or r.rpartition("-")[0].upper() in own_projects]
    people = [p for p in _people(item) if _domain_of(p) not in domains and p not in addresses]
    return replace(item, client=client_name, refs=refs, people=people, project=None)


def _merge_entries(entries: list, own: set) -> list:
    """Merge matching entries ([position, item]) until none match; positions keep the first member's."""
    entries = list(entries)
    changed = True
    while changed:
        changed = False
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                if _same_meeting(entries[i][1], entries[j][1], own):
                    entries[i] = [min(entries[i][0], entries[j][0]), _merge_group([entries[i][1], entries[j][1]])]
                    del entries[j]
                    changed = True
                    break
            if changed:
                break
    return entries


def merge_meetings(items: list, cfg: dict, *, keep_multi_client_loose: bool = False) -> list:
    """Merge duplicate `meeting` and `transcript` items (run after `assign_clients`).

    `cfg` is required: it gives the owner's own addresses, which never count as a shared attendee.
    An unassigned item merged into one client's meeting is reduced first (`_for_client`), so nothing
    of another client's (its Jira keys, its people) joins that client's item. An unassigned item
    flagged `multi_client` (a recording with two clients' people) still joins the one client whose
    meeting it matches. With `keep_multi_client_loose` (the pass after `apply_default_client`), it stays
    unassigned instead, so what the default client took never pulls in a joint meeting or a recording
    linked to one.
    """
    clients = _clients(cfg)
    own = own_addresses(clients)
    entries = [[pos, item] for pos, item in enumerate(items)]
    keep = [e for e in entries if not _mergeable(e[1])]
    by_client: dict = {}
    loose = []
    for e in entries:
        if not _mergeable(e[1]):
            continue
        if not e[1].client:  # None or "": no client
            loose.append(e)
        else:
            by_client.setdefault(e[1].client, []).append(e)

    # 1. Within each client.
    merged_by_client = {c: _merge_entries(group, own) for c, group in by_client.items()}

    # 2. Each unassigned item against every client's meetings. Every item is compared with the
    # step-1 snapshot, and the merges are applied afterwards, so one recording's attendees never
    # decide whether a later recording matches.
    snapshot = {c: [e[1] for e in group] for c, group in merged_by_client.items()}
    unassigned = []
    pending = []
    for entry in loose:
        item = entry[1]
        if keep_multi_client_loose and "multi_client" in item.flags:
            unassigned.append(entry)
            continue
        hits = {}
        for client, group in snapshot.items():
            matching = [(n, m) for n, m in enumerate(group) if _same_meeting(item, m, own)]
            if matching:
                hits[client] = max(matching, key=lambda nm: _overlap_seconds(item, nm[1]))[0]
        if len(hits) == 1:
            client, index = next(iter(hits.items()))
            pending.append((client, index, entry))
        elif len(hits) > 1:
            unassigned.append([entry[0], _with_flag(item, "multi_client")])
        else:
            unassigned.append(entry)
    for client, index, entry in pending:
        target = merged_by_client[client][index]
        target[1] = _merge_group([target[1], _for_client(entry[1], client, target[1], clients)])
        target[0] = min(target[0], entry[0])

    result = keep + unassigned + [e for group in merged_by_client.values() for e in group]
    return [item for _, item in sorted(result, key=lambda e: e[0])]


# --------------------------------------------------------------------------- audience filter

def select_items(items: list, levels: dict, combined: bool) -> tuple:
    """(report, hours, unassigned) for the clients in `levels`.

    `report`: items of the clients in `levels`, without a `summary` client's excluded kinds and
    without any `hours` client's items. `hours`: every item of those clients. `unassigned`: items
    with no client; with `combined` they also go into `report`.
    """
    report, hours, unassigned = [], [], []
    for item in items:
        if not item.client:
            unassigned.append(item)
            if combined:
                report.append(item)
            continue
        level = "full" if combined and item.client in levels else levels.get(item.client)
        if level is None:
            continue
        hours.append(item)
        if level == "full" or (level == "summary" and item.kind not in LEVEL_EXCLUDED["summary"]):
            report.append(item)
    return report, hours, unassigned


def count_dropped(items: list, levels: dict) -> int:
    """How many assigned items `select_items` leaves out because their client is not in `levels`."""
    return sum(1 for item in items if item.client and item.client not in levels)


def _names(names) -> str:
    return ", ".join(sorted(names)) or "none"


def levels_for(cfg: dict, audience: str | None, client: str | None, combined: bool) -> dict:
    """The client -> level map for a run. A wrong or missing choice is a UsageError."""
    clients = _clients(cfg)
    audiences = cfg.get("audiences") if isinstance(cfg.get("audiences"), dict) else {}
    if sum(bool(x) for x in (audience, client, combined)) > 1:
        raise UsageError("give only one of an audience, a client, or --combined")
    if audience:
        if audience not in audiences:
            raise UsageError(f"unknown audience {audience!r}; audiences are: {_names(audiences)}")
        return dict(audiences[audience].get("clients") or {})
    if client:
        if client not in clients:
            raise UsageError(f"unknown client {client!r}; clients are: {_names(clients)}")
        return {client: "full"}
    if combined:
        return {name: "full" for name in clients}
    if len(clients) == 1:
        return {next(iter(clients)): "full"}
    if not clients:
        raise UsageError("no clients are configured; add one with config.py client add NAME")
    raise UsageError(
        "choose an audience, a client, or --combined: "
        f"clients {_names(clients)}; audiences {_names(audiences)}"
    )
