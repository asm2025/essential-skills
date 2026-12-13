"""Mail and calendar records and the rules that turn them into items.

The readers (Outlook over COM, Microsoft Graph) convert what their backend returns into
`MailRecord` and `EventRecord`; everything after that is shared here: which mail is kept, which
events count as meetings, and how both become `Item`s.

This module must not import `ws.sources`: the readers there import it.
"""

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Iterable, Literal

from ws.items import Item, bare_address, extract_refs

SOURCE = "outlook-desktop"
ID_PREFIX = "outlook"
IMPORTANCE_HIGH = 2
NO_SUBJECT = "(no subject)"
_DETAIL_PEOPLE = 3

_PREFIXES = (
    r"fwd|fw|re|aw|wg|sv|vs|tr|rv|رد|إعادة\s+توجيه|回复|转发|答复|回覆|轉寄"
)
_PREFIX_RE = re.compile(rf"^\s*(?:(?:{_PREFIXES})\s*(?:\[\d+\])?\s*[:：]\s*)+", re.IGNORECASE)


@dataclass
class MailRecord:
    id: str
    folder: Literal["sent", "received"]
    subject: str
    when: datetime
    sender: str
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    conversation_id: str | None = None
    importance: int = 1
    flagged: bool = False
    link: str | None = None


@dataclass
class EventRecord:
    id: str
    subject: str
    start: datetime
    end: datetime
    organizer: str
    attendees: list[str] = field(default_factory=list)
    response: Literal["accepted", "organizer", "tentative", "declined", "none"] = "none"
    show_as: Literal["free", "tentative", "busy", "oof", "elsewhere"] = "busy"
    all_day: bool = False
    canceled: bool = False
    link: str | None = None
    join_url: str | None = None


def normalize_subject(s: str | None) -> str:
    """The subject without reply and forward prefixes, whitespace collapsed, casefolded.

    Handles repeated prefixes (`RE: RE: Fw:`), a count (`RE[2]:`), the full-width colon, and the
    German, Swedish, French, Arabic, and Chinese forms.
    """
    text = _PREFIX_RE.sub("", s or "")
    return " ".join(text.split()).casefold()


_SELF_COPY_WINDOW = timedelta(minutes=5)


def _own_mail_as_sent(records: list[MailRecord], own_addresses: Iterable[str]) -> list[MailRecord]:
    """Mail the owner sent, filed by a rule into a folder the reader treats as received, as `sent`.

    A received copy of a mail that also sits in a sent folder (same subject, within minutes: a mail
    to oneself) stays received, so one mail never counts as two sent mails.
    """
    own = {a for a in (bare_address(x) for x in own_addresses) if a}
    if not own:
        return records
    sent = [(normalize_subject(r.subject), r.when) for r in records if r.folder == "sent"]
    out = []
    for rec in records:
        if rec.folder == "received" and bare_address(rec.sender) in own:
            subject = normalize_subject(rec.subject)
            twin = any(s == subject and abs(w - rec.when) <= _SELF_COPY_WINDOW for s, w in sent)
            if not twin:
                rec = replace(rec, folder="sent")
        out.append(rec)
    return out


def select_mail(
    records: list[MailRecord],
    own_addresses: Iterable[str] = (),
) -> list[tuple[MailRecord, str, list[str]]]:
    """The mail to keep, as `(record, kind, flags)` in time order.

    `own_addresses` are the mailbox's own addresses: received-folder mail from one of them is mail
    the owner sent (a rule filed it into a custom folder), so it counts as sent.

    Sent mail is kept. Received mail is kept when it is in a conversation the owner wrote in (the
    same conversation id, or the same normalized subject, which also catches a forward started as
    a new thread), or when it is high importance or flagged. `important` and `flagged` are set on
    any kept received mail that has them.
    """
    records = _own_mail_as_sent(records, own_addresses)
    sent = [r for r in records if r.folder == "sent"]
    sent_conversations = {r.conversation_id for r in sent if r.conversation_id}
    sent_subjects = {s for s in (normalize_subject(r.subject) for r in sent) if s}
    kept: list[tuple[MailRecord, str, list[str]]] = []
    for rec in records:
        if rec.folder == "sent":
            kept.append((rec, "email_sent", []))
            continue
        flags = []
        if rec.importance == IMPORTANCE_HIGH:
            flags.append("important")
        if rec.flagged:
            flags.append("flagged")
        subject = normalize_subject(rec.subject)
        related = bool(
            (rec.conversation_id and rec.conversation_id in sent_conversations)
            or (subject and subject in sent_subjects)
        )
        if related or flags:
            kept.append((rec, "email_received", flags))
    kept.sort(key=lambda entry: entry[0].when)
    return kept


def counts_as_meeting(ev: EventRecord) -> bool:
    """True for an accepted or organized event that is busy (not free), timed, and not canceled."""
    return (
        ev.response in ("accepted", "organizer")
        and ev.show_as != "free"
        and not ev.all_day
        and not ev.canceled
    )


def _people(*groups: Iterable[str]) -> list[str]:
    """Bare lowercase addresses, deduplicated, in order; anything that is not an address is dropped."""
    seen: dict[str, None] = {}
    for group in groups:
        for value in group:
            address = bare_address(value)
            if address:
                seen.setdefault(address, None)
    return list(seen)


def _detail(prefix: str, people: list[str]) -> str:
    if not people:
        return ""
    shown = ", ".join(people[:_DETAIL_PEOPLE])
    more = len(people) - _DETAIL_PEOPLE
    return f"{prefix}: {shown}" + (f" +{more}" if more > 0 else "")


def mail_to_item(
    rec: MailRecord,
    kind: str,
    flags: list[str],
    client: str | None,
    mailbox: str,
    source: str = SOURCE,
    id_prefix: str = ID_PREFIX,
) -> Item:
    """An item for one kept mail. `mailbox` is the mailbox's configured name (it keys the id).

    The id is `<id_prefix>:<mailbox>:<record id>`; each backend passes its own prefix.
    """
    sender = _people([rec.sender])
    recipients = _people(rec.to, rec.cc)
    if kind == "email_sent":
        detail = _detail("to", recipients)
    else:
        detail = _detail("from", sender)
    return Item(
        id=f"{id_prefix}:{mailbox}:{rec.id}",
        source=source,
        kind=kind,
        start=rec.when.isoformat(),
        end=None,
        title=rec.subject.strip() or NO_SUBJECT,
        detail=detail,
        client=client,
        project=None,
        link=rec.link,
        people=_people([rec.sender], rec.to, rec.cc),
        refs=extract_refs(rec.subject),
        flags=list(flags),
        thread=rec.conversation_id or normalize_subject(rec.subject) or None,
    )


def event_to_item(
    ev: EventRecord,
    client: str | None,
    mailbox: str,
    upcoming: bool,
    source: str = SOURCE,
    id_prefix: str = ID_PREFIX,
) -> Item:
    """An item for a calendar event that counts as a meeting; ValueError for one that does not."""
    if not counts_as_meeting(ev):
        raise ValueError(f"event {ev.id!r} does not count as a meeting")
    return Item(
        id=f"{id_prefix}:{mailbox}:{ev.id}",
        source=source,
        kind="meeting",
        start=ev.start.isoformat(),
        end=ev.end.isoformat(),
        title=ev.subject.strip() or NO_SUBJECT,
        detail=f"response: {ev.response}",
        client=client,
        project=None,
        link=ev.link,
        people=_people([ev.organizer], ev.attendees),
        refs=extract_refs(ev.subject),
        flags=["upcoming"] if upcoming else [],
        thread=None,
    )


def events_to_items(
    events: Iterable[EventRecord],
    client: str | None,
    mailbox: str,
    upcoming: bool,
    source: str = SOURCE,
    id_prefix: str = ID_PREFIX,
) -> list[Item]:
    """Items for the events that count as meetings; the others are left out."""
    return [
        event_to_item(ev, client, mailbox, upcoming, source, id_prefix)
        for ev in events
        if counts_as_meeting(ev)
    ]
