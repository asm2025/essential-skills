"""The Microsoft Graph reader: mail, calendar, Teams chat, and Teams transcripts of a `graph` mailbox.

A mailbox is read through three independent targets, so a missing consent for one data type does
not hide the others: `<name>` (mail and calendar), `<name> teams`, and `<name> transcripts`. Each
needs a cached sign-in (`auth.py login <name>`); without one the target is skipped. A mailbox with
no token cache on this machine is signed in for the run by `collect.py run --sign-in`.

The converters (`graph_message_to_record`, `graph_event_to_record`, `graph_chat_message_to_item`)
are pure. The mail rules and the items for mail and meetings are shared with the Outlook reader
through `ws.mail`. The HTTP lives in `ws.graph_client`; importing this module never signs in or
touches the network.
"""

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from ws import graph_auth
from ws.cli import RuntimeFailure
from ws.graph_client import GraphClient, GraphError
from ws.items import Item, bare_address, extract_refs, in_period
from ws.mail import (
    NO_SUBJECT,
    EventRecord,
    MailRecord,
    counts_as_meeting,
    event_to_item,
    mail_to_item,
    select_mail,
)
from ws.period import Period
from ws.sources.base import RunContext, SourceState, TargetIterator, TargetUnavailable
from ws.sources.text import one_line
from ws.times import parse_source_time, to_utc_z
from ws.transcript_text import last_cue_end, vtt_to_text

BACKEND = "graph"
PAGE_SIZE = 100
CHAT_PAGE_SIZE = 50  # the most /me/chats and chat messages give per page
TRANSCRIPT_LIMIT = 2000

MAIL_FIELDS = (
    "id,subject,sentDateTime,receivedDateTime,from,toRecipients,ccRecipients,"
    "conversationId,importance,flag,webLink,isDraft"
)
EVENT_FIELDS = (
    "id,subject,start,end,organizer,attendees,responseStatus,showAs,isAllDay,"
    "isCancelled,onlineMeeting,webLink"
)
_RESPONSE = {
    "accepted": "accepted",
    "organizer": "organizer",
    "tentativelyAccepted": "tentative",
    "declined": "declined",
    "none": "none",
    "notResponded": "none",
}
_SHOW_AS = {
    "free": "free", "tentative": "tentative", "busy": "busy", "oof": "oof",
    "workingElsewhere": "elsewhere", "unknown": "busy",
}
_HTML_BREAK_RE = re.compile(r"<\s*(?:br\s*/?|/p|/div|/li)\s*>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]*>")


def configured(client_cfg: dict) -> bool:
    """The client has a mailbox read through Graph (ruling R2)."""
    return bool(graph_auth.client_graph_mailboxes(client_cfg))


def signed_in_client(mailbox: dict, allow_plaintext: bool, sign_in: bool = False) -> GraphClient:
    """A client for the mailbox, from its cached sign-in; TargetUnavailable when there is none.

    A mailbox with no token cache on this machine has no sign-in to find. With `sign_in` the owner
    signs in now, in this process, and the sign-in is kept in memory (refreshed as needed) for the rest of the run; without
    it the mailbox is skipped with the way to fix it.
    """
    name = mailbox["name"]
    refresh = lambda: graph_auth.silent_token(mailbox, allow_plaintext)  # noqa: E731
    try:
        token = graph_auth.silent_token(mailbox, allow_plaintext)
    except (RuntimeFailure, OSError, ValueError) as exc:
        raise TargetUnavailable(name, f"sign-in check failed: {exc}") from exc
    if not token:
        try:
            kind = graph_auth.token_store_kind(mailbox, allow_plaintext)
        except (RuntimeFailure, OSError, ValueError) as exc:
            raise TargetUnavailable(name, f"sign-in check failed: {exc}") from exc
        if kind != "none":
            raise TargetUnavailable(name, f"not signed in; run auth.py login {name}")
        if not sign_in:
            raise TargetUnavailable(name, graph_auth.NO_CACHE_HELP)
        try:
            token = graph_auth.sign_in_for_session(mailbox)
        except (RuntimeFailure, OSError, ValueError) as exc:
            raise TargetUnavailable(name, f"sign-in failed: {exc}") from exc
        refresh = lambda: graph_auth.session_token(mailbox)  # noqa: E731 - the in-memory app refreshes it
    return GraphClient(token, refresh=refresh)


# --- converters ---------------------------------------------------------------------------


def _address(entry: Any) -> str:
    """The `emailAddress.address` of a recipient-like object, or an empty string."""
    inner = entry.get("emailAddress") if isinstance(entry, dict) else None
    address = inner.get("address") if isinstance(inner, dict) else None
    return address if isinstance(address, str) else ""


def _addresses(entries: Any) -> list[str]:
    return [a for a in (_address(e) for e in entries or []) if a]


def _time(value: Any) -> datetime:
    moment = parse_source_time(value)
    if moment is None:
        raise ValueError(f"not a time: {value!r}")
    return moment


def graph_message_to_record(m: dict, folder_kind: str) -> MailRecord:
    """A MailRecord from a Graph message. `folder_kind` is `sent` or `received`.

    A message with no usable time raises ValueError (a draft has no sent time).
    """
    sent = folder_kind == "sent"
    when = _time(m.get("sentDateTime") if sent else m.get("receivedDateTime") or m.get("sentDateTime"))
    importance = {"high": 2, "low": 0}.get(str(m.get("importance") or "").lower(), 1)
    flag = m.get("flag")
    conversation = m.get("conversationId")
    link = m.get("webLink")
    return MailRecord(
        id=str(m["id"]),
        folder="sent" if sent else "received",
        subject=(m.get("subject") or "").strip(),
        when=when,
        sender=_address(m.get("from")),
        to=_addresses(m.get("toRecipients")),
        cc=_addresses(m.get("ccRecipients")),
        conversation_id=conversation if isinstance(conversation, str) and conversation else None,
        importance=importance,
        flagged=isinstance(flag, dict) and flag.get("flagStatus") == "flagged",
        link=link if isinstance(link, str) and link else None,
    )


def _event_time(value: Any) -> datetime:
    """An aware time from Graph's `{dateTime, timeZone}`; UTC unless the zone is an IANA name."""
    if not isinstance(value, dict):
        raise ValueError(f"not an event time: {value!r}")
    moment = _time(value.get("dateTime"))  # a time with no offset is read as UTC
    zone = str(value.get("timeZone") or "UTC")
    if zone.upper() in ("UTC", "ETC/UTC", "GMT"):
        return moment
    try:
        return moment.replace(tzinfo=ZoneInfo(zone))
    except Exception:  # noqa: BLE001 - a Windows zone name: only UTC was asked for
        raise ValueError(f"unsupported time zone {zone!r}") from None


def graph_event_to_record(e: dict) -> EventRecord:
    """An EventRecord from a Graph event (read with `Prefer: outlook.timezone="UTC"`)."""
    meeting = e.get("onlineMeeting")
    join_url = meeting.get("joinUrl") if isinstance(meeting, dict) else None
    status = e.get("responseStatus")
    response = _RESPONSE.get(status.get("response") if isinstance(status, dict) else None, "none")
    link = e.get("webLink")
    return EventRecord(
        id=str(e["id"]),
        subject=(e.get("subject") or "").strip(),
        start=_event_time(e.get("start")),
        end=_event_time(e.get("end")),
        organizer=_address(e.get("organizer")),
        attendees=_addresses(e.get("attendees")),
        response=response,
        show_as=_SHOW_AS.get(str(e.get("showAs") or ""), "busy"),
        all_day=bool(e.get("isAllDay")),
        canceled=bool(e.get("isCancelled")),
        link=link if isinstance(link, str) and link else None,
        join_url=join_url if isinstance(join_url, str) and join_url else None,
    )


def _plain(content: Any, content_type: Any) -> str:
    """A chat message body as plain text."""
    text = content if isinstance(content, str) else ""
    if str(content_type or "").lower() == "html":
        text = html.unescape(_HTML_TAG_RE.sub("", _HTML_BREAK_RE.sub(" ", text)))
    return " ".join(text.split())


def _chat_label(chat: dict, me_id: str) -> str:
    topic = (chat.get("topic") or "").strip()
    if topic:
        return topic
    others = [
        m.get("displayName") or ""
        for m in chat.get("members") or []
        if isinstance(m, dict) and m.get("userId") != me_id
    ]
    names = ", ".join(n for n in others[:3] if n)
    if len(others) > 3:
        names += f" +{len(others) - 3}"
    return f"chat with {names}" if names else "chat"


def graph_chat_message_to_item(
    msg: dict, chat: dict, me_id: str, client: str, mailbox: str
) -> Item | None:
    """An item for a Teams message I sent; None for anyone else's, system events, and deleted ones.

    `chat` is the entry of `/me/chats?$expand=members,lastMessagePreview`. `mailbox` (the configured name) keys the id.
    """
    if msg.get("messageType") not in (None, "message") or msg.get("deletedDateTime"):
        return None
    user = (msg.get("from") or {}).get("user") if isinstance(msg.get("from"), dict) else None
    sender = user.get("id") if isinstance(user, dict) else None
    if not sender or sender != me_id:
        return None
    moment = parse_source_time(msg.get("createdDateTime"))
    if moment is None:
        return None
    body = msg.get("body") if isinstance(msg.get("body"), dict) else {}
    text = _plain(body.get("content"), body.get("contentType"))
    members = [m for m in chat.get("members") or [] if isinstance(m, dict)]
    people = []
    for address in (bare_address(m.get("email") or "") for m in members):
        if address and address not in people:
            people.append(address)
    label = _chat_label(chat, me_id)
    prefix = f"graph:{mailbox}:chat"
    link = msg.get("webUrl")
    return Item(
        id=f"{prefix}:{msg['id']}",
        source="graph",
        kind="chat",
        start=moment.isoformat(),
        end=None,
        title=f"Teams {label}",
        detail=one_line(text),
        client=client,
        project=None,
        link=link if isinstance(link, str) and link else None,
        people=people,
        refs=extract_refs(chat.get("topic") or "", text),
        flags=[],
        thread=chat.get("id") if isinstance(chat.get("id"), str) else None,
    )


# --- mail and calendar --------------------------------------------------------------------


def _resolve_folders(client: GraphClient, entries: list[str], where: str) -> list[tuple[str, str]]:
    """The configured folders as `(folder id, kind)`, each folder once.

    `Sent Items` and `Inbox` (the first segment of an entry) are Graph's well-known `sentitems` and
    `inbox`, whatever language the mailbox shows them in; any other entry is found by display name
    from the top of the mailbox. A trailing `/*` means every subfolder, recursively, not the folder
    itself. A folder that is not found raises TargetUnavailable.
    """
    found: dict[str, str] = {}

    def children(folder_id: str) -> Iterator[dict]:
        return client.pages(f"/me/mailFolders/{folder_id}/childFolders", {"$top": PAGE_SIZE})

    def named(folders: Iterator[dict], name: str) -> dict | None:
        wanted = name.strip().casefold()
        return next(
            (f for f in folders if str(f.get("displayName") or "").strip().casefold() == wanted), None
        )

    def descendants(folder_id: str) -> Iterator[str]:
        for child in children(folder_id):
            yield child["id"]
            yield from descendants(child["id"])

    for entry in entries:
        text = entry.strip().strip("/")
        recursive = text.endswith("/*")
        if recursive:
            text = text[:-2]
        parts = [p for p in text.split("/") if p.strip()]
        if not parts:
            raise TargetUnavailable(where, f"folder entry {entry!r} names no folder")
        first = parts[0].strip().casefold()
        kind = "received"
        if first == "sent items":
            folder, kind = client.get("/me/mailFolders/sentitems"), "sent"
        elif first == "inbox":
            folder = client.get("/me/mailFolders/inbox")
        else:
            folder = named(client.pages("/me/mailFolders", {"$top": PAGE_SIZE}), parts[0])
        for part in parts[1:]:
            folder = named(children(folder["id"]), part) if folder else None
        if not folder:
            raise TargetUnavailable(where, f"folder {entry!r} not found")
        ids = list(descendants(folder["id"])) if recursive else [folder["id"]]
        for folder_id in ids:
            found.setdefault(folder_id, kind)
    return list(found.items())


def folder_paths(client: GraphClient) -> list[str]:
    """The mailbox's folders as paths from the top (`Inbox`, `Inbox/Clients/Woodgrove`, `Sent Items`).

    This is the list a `folders` entry is chosen from; the top-level folders come first, each
    followed by its subfolders.
    """
    paths: list[str] = []

    def walk(folders: Iterator[dict], prefix: str) -> None:
        for folder in folders:
            path = prefix + str(folder.get("displayName") or "")
            paths.append(path)
            if folder.get("childFolderCount", 1):
                walk(
                    client.pages(f"/me/mailFolders/{folder['id']}/childFolders", {"$top": PAGE_SIZE}),
                    path + "/",
                )

    walk(client.pages("/me/mailFolders", {"$top": PAGE_SIZE}), "")
    return paths


def _read_mail(client: GraphClient, folder_id: str, kind: str, period: Period) -> list[MailRecord]:
    column = "sentDateTime" if kind == "sent" else "receivedDateTime"
    params = {
        "$filter": f"{column} ge {to_utc_z(period.start)} and {column} lt {to_utc_z(period.end)}",
        "$select": MAIL_FIELDS,
        "$top": PAGE_SIZE,
    }
    records = []
    for message in client.pages(f"/me/mailFolders/{folder_id}/messages", params):
        if message.get("isDraft"):
            continue
        if message.get("@odata.type") not in (None, "#microsoft.graph.message"):
            continue  # an event message (meeting request or response), a calendar sharing message: not mail
        try:
            record = graph_message_to_record(message, kind)
        except (KeyError, TypeError, ValueError):
            continue
        if period.start <= record.when < period.end:
            records.append(record)
    return records


def _read_events(client: GraphClient, start: datetime, end: datetime) -> list[EventRecord]:
    params = {
        "startDateTime": to_utc_z(start),
        "endDateTime": to_utc_z(end),
        "$select": EVENT_FIELDS,
        "$top": PAGE_SIZE,
    }
    events = []
    for entry in client.pages("/me/calendarView", params):
        try:
            event = graph_event_to_record(entry)
        except (KeyError, TypeError, ValueError):
            continue
        if start <= event.start < end:
            events.append(event)
    return events


def _mail_items(records: list[MailRecord], client: str, mailbox: str, address: str = "") -> list[Item]:
    return [
        mail_to_item(rec, kind, flags, client, mailbox, BACKEND, id_prefix=BACKEND)
        for rec, kind, flags in select_mail(records, [address] if address else [])
    ]


def _meeting_items(events: list[EventRecord], client: str, mailbox: str, upcoming: bool) -> list[Item]:
    return [
        event_to_item(ev, client, mailbox, upcoming, BACKEND, id_prefix=BACKEND)
        for ev in events
        if counts_as_meeting(ev)
    ]


# --- transcripts --------------------------------------------------------------------------


def _quote(value: str) -> str:
    """An OData string literal's content: single quotes doubled."""
    return value.replace("'", "''")


def _cut(text: str, deep: bool) -> str:
    if deep or len(text) <= TRANSCRIPT_LIMIT:
        return text
    return text[: TRANSCRIPT_LIMIT - 1].rstrip() + "…"


_MATCH_SLACK = timedelta(minutes=15)  # a transcript may be created a little before the scheduled start


def _event_for(created: datetime, events: list[EventRecord]) -> EventRecord | None:
    """The occurrence a transcript belongs to: the one running when it was created, nearest first."""
    moment = created.astimezone(timezone.utc)
    running = [
        e for e in events
        if e.start.astimezone(timezone.utc) - _MATCH_SLACK <= moment <= e.end.astimezone(timezone.utc)
    ]
    return min(running, key=lambda e: abs(e.start.astimezone(timezone.utc) - moment), default=None)


def _addresses_of(event: EventRecord) -> list[str]:
    people: list[str] = []
    for address in (bare_address(a) for a in [event.organizer, *event.attendees]):
        if address and address not in people:
            people.append(address)
    return people


def _transcript_items(
    client: GraphClient,
    events: list[EventRecord],
    client_name: str,
    mailbox: str,
    deep: bool,
    period: Period,
) -> list[Item]:
    """Items for the transcripts, created in the period, of the online meetings I attended.

    The meeting is found by the event's join URL, once per URL: every occurrence of a recurring
    series shares one, and the series' transcripts are listed under it, so a transcript is kept
    only when it was created in the period and is read once (by id). Each item is dated from its
    transcript (`createdDateTime`); its end is the matching occurrence's end, else the transcript's
    last cue, else none. An event without a join URL is not looked up.

    Only a 404 means "no transcript here" (`/me/onlineMeetings` returns only meetings I
    organized). Any other GraphError propagates, so the caller skips the target with its reason.
    """
    by_url: dict[str, list[EventRecord]] = {}
    for event in events:
        if event.join_url and counts_as_meeting(event):
            by_url.setdefault(event.join_url, []).append(event)
    items: list[Item] = []
    seen: set[str] = set()
    for join_url, occurrences in by_url.items():
        try:
            meetings = list(client.pages(
                "/me/onlineMeetings", {"$filter": f"JoinWebUrl eq '{_quote(join_url)}'"}
            ))
            if not meetings:
                continue
            base = f"/me/onlineMeetings/{meetings[0]['id']}/transcripts"
            for transcript in client.pages(base):
                created = parse_source_time(transcript.get("createdDateTime"))
                if created is None or not (period.start <= created < period.end):
                    continue
                if transcript["id"] in seen:
                    continue
                try:
                    vtt = client.text(f"{base}/{transcript['id']}/content", {"$format": "text/vtt"})
                except GraphError as exc:
                    if exc.status == 404:
                        continue  # this transcript is gone; the series' others are still read
                    raise
                seen.add(transcript["id"])
                text, _ = vtt_to_text(vtt)
                if not text:
                    continue
                event = _event_for(created, occurrences)
                source = event or occurrences[0]
                if event is not None:
                    end = event.end
                else:
                    cue = last_cue_end(vtt)
                    end = created + cue if cue is not None else None
                items.append(Item(
                    id=f"graph:{mailbox}:transcript:{transcript['id']}",
                    source="graph",
                    kind="transcript",
                    start=created.isoformat(),
                    end=end.isoformat() if end is not None else None,
                    title=source.subject.strip() or NO_SUBJECT,
                    detail=_cut(text, deep),
                    client=client_name,
                    link=source.link,
                    people=_addresses_of(source),
                    refs=extract_refs(source.subject),
                ))
        except GraphError as exc:
            if exc.status == 404:
                continue  # this meeting has no transcript to read
            raise
        except (KeyError, TypeError):
            continue  # an entry of an unexpected shape
    return items


# --- the reader ---------------------------------------------------------------------------


def _fail(name: str, exc: GraphError, needs: str) -> TargetUnavailable:
    reason = str(exc)
    if exc.status in (401, 403):
        reason += f" for {needs} ({graph_auth.CONSENT_HELP})"
    return TargetUnavailable(name, reason)


class _Mailbox:
    """One mailbox of a run: its client, made once, and the period's events, read once."""

    def __init__(self, mailbox: dict, client_name: str, period: Period, ctx: RunContext, allow_plaintext: bool):
        self.mailbox = mailbox
        self.name = mailbox["name"]
        self.client_name = client_name
        self.period = period
        self.ctx = ctx
        self.allow_plaintext = allow_plaintext
        self._graph: GraphClient | None = None
        self._failure: TargetUnavailable | None = None
        self._events: list[EventRecord] | None = None

    def graph(self) -> GraphClient:
        if self._failure:
            raise self._failure
        if self._graph is None:
            try:
                sign_in = self.ctx.sign_in
                wanted = sign_in == "all" or (isinstance(sign_in, (set, frozenset)) and self.name in sign_in)
                self._graph = signed_in_client(self.mailbox, self.allow_plaintext, wanted)
            except TargetUnavailable as exc:
                self._failure = exc
                raise
        return self._graph

    def events(self) -> list[EventRecord]:
        if self._events is None:
            self._events = _read_events(self.graph(), self.period.start, self.period.end)
        return self._events

    def mail_and_calendar(self) -> list[Item]:
        graph = self.graph()
        mailbox, name = self.mailbox, self.name
        try:
            folders = _resolve_folders(graph, list(mailbox.get("folders") or []), name)
            records: dict[str, MailRecord] = {}
            for folder_id, kind in folders:
                for record in _read_mail(graph, folder_id, kind, self.period):
                    records.setdefault(record.id, record)
            items = _mail_items(list(records.values()), self.client_name, name, mailbox.get("address", ""))
            if mailbox.get("calendar", True):
                events = self.events()
                items += _meeting_items(events, self.client_name, name, False)
                upcoming_end = (self.ctx.upcoming_end or {}).get(self.client_name)
                if upcoming_end is not None and self.ctx.now < upcoming_end:
                    known = {e.id for e in events}
                    ahead = [
                        e for e in _read_events(graph, self.ctx.now, upcoming_end) if e.id not in known
                    ]
                    items += _meeting_items(ahead, self.client_name, name, True)
        except GraphError as exc:
            raise _fail(name, exc, "Mail.Read and Calendars.Read") from exc
        return items

    def teams(self) -> list[Item]:
        graph = self.graph()
        label = f"{self.name} teams"
        try:
            chats = list(graph.pages("/me/chats", {"$expand": "members,lastMessagePreview", "$top": CHAT_PAGE_SIZE}))
            me_id = self._me_id(graph, chats)
            items: list[Item] = []
            for chat in chats:
                preview = chat.get("lastMessagePreview")
                last = parse_source_time(preview.get("createdDateTime")) if isinstance(preview, dict) else None
                if last is not None and last < self.period.start:
                    continue  # nothing in this chat since the period began
                # Graph filters a chat's messages by createdDateTime only with `lt`: ask for the
                # messages before the period's end, newest first, and stop at the first one before its start.
                params = {
                    "$filter": f"createdDateTime lt {to_utc_z(self.period.end)}",
                    "$orderby": "createdDateTime desc",
                    "$top": CHAT_PAGE_SIZE,
                }
                for message in graph.pages(f"/me/chats/{chat['id']}/messages", params):
                    created = parse_source_time(message.get("createdDateTime"))
                    if created is not None and created < self.period.start:
                        break
                    item = graph_chat_message_to_item(message, chat, me_id, self.client_name, self.name)
                    if item is not None and in_period(item, self.period):
                        items.append(item)
        except GraphError as exc:
            raise _fail(label, exc, "Chat.Read") from exc
        return sorted(items, key=lambda i: (i.start, i.id))

    def _me_id(self, graph: GraphClient, chats: list[dict]) -> str:
        """My Graph user id: from `/me`, else the member of a chat that has my address."""
        try:
            me = graph.get("/me", {"$select": "id"}).get("id")
            if isinstance(me, str) and me:
                return me
        except GraphError:
            pass
        wanted = self.mailbox["address"].strip().lower()
        for chat in chats:
            for member in chat.get("members") or []:
                if isinstance(member, dict) and str(member.get("email") or "").lower() == wanted:
                    if member.get("userId"):
                        return str(member["userId"])
        raise TargetUnavailable(f"{self.name} teams", "cannot tell which Teams messages are yours")

    def transcripts(self) -> list[Item]:
        graph = self.graph()
        label = f"{self.name} transcripts"
        try:
            return _transcript_items(
                graph, self.events(), self.client_name, self.name, self.ctx.deep, self.period
            )
        except GraphError as exc:
            raise _fail(label, exc, "OnlineMeetings.Read and OnlineMeetingTranscript.Read.All") from exc


def probe(cfg: dict, client: str, client_cfg: dict) -> list[SourceState]:
    """Ready for each mailbox with a cached sign-in. The cache is read; no token is requested."""
    allow_plaintext = graph_auth.plaintext_allowed(cfg)
    states = []
    for mailbox in graph_auth.client_graph_mailboxes(client_cfg):
        name = mailbox["name"]
        try:
            signed_in = graph_auth.is_signed_in(mailbox, allow_plaintext)
        except (RuntimeFailure, OSError, ValueError) as exc:
            states.append(SourceState(BACKEND, client, name, "skipped", 0, f"sign-in check failed: {exc}"))
            continue
        if signed_in:
            states.append(SourceState(BACKEND, client, name, "ok"))
            continue
        try:
            kind = graph_auth.token_store_kind(mailbox, allow_plaintext)
        except (RuntimeFailure, OSError, ValueError) as exc:
            states.append(SourceState(BACKEND, client, name, "skipped", 0, f"sign-in check failed: {exc}"))
            continue
        reason = graph_auth.NO_CACHE_HELP if kind == "none" else f"not signed in; run auth.py login {name}"
        states.append(SourceState(BACKEND, client, name, "skipped", 0, reason))
    return states


def collect_graph(
    cfg: dict, client: str, client_cfg: dict, period: Period, ctx: RunContext
) -> TargetIterator:
    """Mail, calendar, Teams chat, and transcripts of the client's `graph` mailboxes.

    One target per mailbox for mail and calendar, plus `<name> teams` when the mailbox has
    `teams` on and `<name> transcripts` when it has `transcripts` on.
    """
    allow_plaintext = graph_auth.plaintext_allowed(cfg)
    jobs = []
    for mailbox in graph_auth.client_graph_mailboxes(client_cfg):
        reading = _Mailbox(mailbox, client, period, ctx, allow_plaintext)
        jobs.append((reading.name, reading.mail_and_calendar))
        if mailbox.get("teams", True):
            jobs.append((f"{reading.name} teams", reading.teams))
        if mailbox.get("transcripts", False):
            jobs.append((f"{reading.name} transcripts", reading.transcripts))
    return TargetIterator(jobs)
