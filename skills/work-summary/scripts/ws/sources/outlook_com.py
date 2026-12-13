"""The classic Outlook reader: mail and calendar of an `outlook-desktop` mailbox, over COM.

Windows only, and only the classic desktop client (the new Outlook has no COM). `pywin32` is
imported inside the reader, so this module loads on any OS and in the tests.

Every mailbox reads its own account's store (`account.DeliveryStore`), never the profile's default
store: a profile with two accounts would otherwise put one client's mail under another client.
Only `com_mail_to_record`, `com_event_to_record`, and `smtp_address` touch COM attributes of mail
and calendar items; the rules after that live in `ws.mail`.
"""

import sys
from datetime import datetime, timedelta, timezone, tzinfo
from functools import partial
from typing import Any, Iterator

from ws.items import Item, bare_address
from ws.mail import (
    EventRecord,
    MailRecord,
    events_to_items,
    mail_to_item,
    select_mail,
)
from ws.period import Period, client_tz
from ws.sources.base import (
    RunContext,
    SourceState,
    SourceUnavailable,
    TargetIterator,
    TargetUnavailable,
)

BACKEND = "outlook-desktop"
PR_SMTP_ADDRESS = "http://schemas.microsoft.com/mapi/proptag/0x39FE001E"

OL_FOLDER_SENT_MAIL = 5
OL_FOLDER_INBOX = 6
OL_FOLDER_CALENDAR = 9
OL_MAIL_ITEM_FOLDER = 0  # Folder.DefaultItemType of a mail folder
OL_TO, OL_CC = 1, 2  # Recipient.Type; 3 is Bcc
OL_ORGANIZER, OL_RESOURCE = 0, 3  # Recipient.Type of an appointment
OL_FLAG_MARKED = 2
MEETING_CANCELED = (5, 7)  # olMeetingCanceled, olMeetingReceivedAndCanceled

_RESPONSE = {1: "organizer", 2: "tentative", 3: "accepted", 4: "declined", 0: "none", 5: "none"}
_SHOW_AS = {0: "free", 1: "tentative", 2: "busy", 3: "oof", 4: "elsewhere"}

# DASL times are compared in UTC; the window is widened by a day each side and the exact period
# is applied to the records afterwards, so a locale or time-zone surprise cannot drop mail.
_QUERY_MARGIN = timedelta(days=1)


def configured(client_cfg: dict) -> bool:
    """The client has a mailbox read through classic Outlook (ruling R2)."""
    return bool(_mailboxes(client_cfg))


def _mailboxes(client_cfg: dict) -> list[dict]:
    return [
        mb for mb in client_cfg.get("mailboxes") or [] if mb.get("backend") == BACKEND
    ]


def _com_errors() -> tuple[type[BaseException], ...]:
    try:
        from pywintypes import com_error  # type: ignore[import-not-found]
    except ImportError:
        return ()
    return (com_error,)


def _opt(obj: Any, name: str, default: Any = None) -> Any:
    """An attribute that may be missing or fail to read (COM raises on some item types)."""
    try:
        return getattr(obj, name)
    except Exception:  # noqa: BLE001 - COM errors have no common base worth naming
        return default


def _each(collection: Any) -> Iterator[Any]:
    """The members of a COM collection (or a list): iterates, else walks Count and Item."""
    if collection is None:
        return
    try:
        iterator = iter(collection)
    except TypeError:
        for index in range(1, int(collection.Count) + 1):
            yield collection.Item(index)
        return
    yield from iterator


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _to_aware(value: Any, local_tz: tzinfo) -> datetime:
    """A COM time as an aware time in the machine's zone.

    Outlook stores local wall-clock times. pywin32 hands them back naive, or labeled with a zone
    that is not reliably the machine's, so the wall-clock fields are kept and the machine's real
    IANA zone is attached.

    A wall-clock time is ambiguous or missing twice a year, and `fold` (left at 0) settles it: in the
    repeated hour of a fall-back change the first occurrence is taken, and a time inside a
    spring-forward gap (which never existed) is read with the offset from before the change.
    """
    if not isinstance(value, datetime):
        raise TypeError(f"not a time: {value!r}")
    return datetime(
        value.year, value.month, value.day, value.hour, value.minute, value.second,
        value.microsecond, tzinfo=local_tz,
    )


def _property_smtp(obj: Any) -> str | None:
    try:
        value = obj.PropertyAccessor.GetProperty(PR_SMTP_ADDRESS)
    except Exception:  # noqa: BLE001
        return None
    return bare_address(value) if isinstance(value, str) else None


def smtp_address(entry: Any) -> str | None:
    """The bare lowercase SMTP address of an AddressEntry, or None when it cannot be resolved.

    An Exchange entry (`/O=EXCHANGELABS/...`) is resolved through `GetExchangeUser()` and then the
    `PR_SMTP_ADDRESS` property; the legacy DN itself is never returned.
    """
    if entry is None:
        return None
    raw = _opt(entry, "Address")
    if isinstance(raw, str) and not raw.strip().upper().startswith("/O="):
        found = bare_address(raw)
        if found:
            return found
    try:
        user = entry.GetExchangeUser()
        found = bare_address(user.PrimarySmtpAddress) if user is not None else None
    except Exception:  # noqa: BLE001
        found = None
    return found or _property_smtp(entry)


def _recipient_address(recipient: Any) -> str | None:
    found = smtp_address(_opt(recipient, "AddressEntry"))
    if found:
        return found
    raw = _opt(recipient, "Address")
    if isinstance(raw, str) and not raw.strip().upper().startswith("/O="):
        found = bare_address(raw)
        if found:
            return found
    return _property_smtp(recipient)


def _sender_address(obj: Any) -> str:
    found = smtp_address(_opt(obj, "Sender"))
    if found:
        return found
    raw = _opt(obj, "SenderEmailAddress")
    return (bare_address(raw) if isinstance(raw, str) else None) or ""


def _recipients_by_type(obj: Any) -> dict[int, list[str]]:
    """Resolved SMTP addresses of `obj.Recipients`, by Recipient.Type; unresolved ones dropped."""
    grouped: dict[int, list[str]] = {}
    for recipient in _each(_opt(obj, "Recipients")):
        address = _recipient_address(recipient)
        if address:
            kind = _opt(recipient, "Type", OL_TO)
            grouped.setdefault(kind if isinstance(kind, int) else OL_TO, []).append(address)
    return grouped


def com_mail_to_record(obj: Any, folder_kind: str, local_tz: tzinfo) -> MailRecord:
    """A MailRecord from an Outlook MailItem. `folder_kind` is `sent` or `received`."""
    when = _to_aware(obj.SentOn if folder_kind == "sent" else obj.ReceivedTime, local_tz)
    recipients = _recipients_by_type(obj)
    conversation = _opt(obj, "ConversationID")
    importance = _opt(obj, "Importance", 1)
    return MailRecord(
        id=str(obj.EntryID),
        folder="sent" if folder_kind == "sent" else "received",
        subject=_text(_opt(obj, "Subject", "")),
        when=when,
        sender=_sender_address(obj),
        to=recipients.get(OL_TO, []),
        cc=recipients.get(OL_CC, []),
        conversation_id=conversation if isinstance(conversation, str) and conversation else None,
        importance=importance if isinstance(importance, int) else 1,
        flagged=_opt(obj, "FlagStatus", 0) == OL_FLAG_MARKED,
        link=None,
    )


def _organizer_address(obj: Any, recipients: dict[int, list[str]]) -> str:
    try:
        found = smtp_address(obj.GetOrganizer())
    except Exception:  # noqa: BLE001
        found = None
    if found:
        return found
    if recipients.get(OL_ORGANIZER):
        return recipients[OL_ORGANIZER][0]
    raw = _opt(obj, "Organizer")
    return (bare_address(raw) if isinstance(raw, str) else None) or ""


def com_event_to_record(obj: Any, local_tz: tzinfo) -> EventRecord:
    """An EventRecord from an Outlook AppointmentItem.

    An appointment that is not a meeting (`MeetingStatus == olNonMeeting`) has no attendees and
    counts as the owner's own (`organizer`). An occurrence of a recurring series shares the
    series' EntryID, so its id also carries the occurrence's start (UTC).
    """
    start = _to_aware(obj.Start, local_tz)
    end = _to_aware(obj.End, local_tz)
    status = _opt(obj, "MeetingStatus", 0) or 0
    if status == 0:
        response = "organizer"
    else:
        response = _RESPONSE.get(_opt(obj, "ResponseStatus", 0), "none")
    recipients = _recipients_by_type(obj)
    attendees = [
        address
        for kind, addresses in recipients.items()
        if kind not in (OL_ORGANIZER, OL_RESOURCE)
        for address in addresses
    ]
    event_id = str(obj.EntryID)
    if _opt(obj, "IsRecurring", False):
        event_id += ":" + start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return EventRecord(
        id=event_id,
        subject=_text(_opt(obj, "Subject", "")),
        start=start,
        end=end,
        organizer=_organizer_address(obj, recipients),
        attendees=attendees,
        response=response,
        show_as=_SHOW_AS.get(_opt(obj, "BusyStatus", 2), "busy"),
        all_day=bool(_opt(obj, "AllDayEvent", False)),
        canceled=status in MEETING_CANCELED,
        link=None,
    )


# --- folders ------------------------------------------------------------------------------


def _find_account(namespace: Any, address: str) -> Any | None:
    wanted = address.strip().lower()
    for account in _each(_opt(namespace, "Accounts")):
        if _text(_opt(account, "SmtpAddress", "")).lower() == wanted:
            return account
    return None


def _child(folder: Any, name: str) -> Any | None:
    for child in _each(_opt(folder, "Folders")):
        if _text(_opt(child, "Name", "")).casefold() == name.casefold():
            return child
    return None


def _descendants(folder: Any) -> Iterator[Any]:
    for child in _each(_opt(folder, "Folders")):
        yield child
        yield from _descendants(child)


def folder_paths(namespace: Any, address: str) -> list[str]:
    """The mail folders of an account's store as paths from its root (`Inbox/Clients`).

    Raises TargetUnavailable when the address is not an account of the profile.
    """
    account = _find_account(namespace, address)
    if account is None:
        raise TargetUnavailable(address, f"account {address} not in Outlook")
    paths: list[str] = []

    def walk(folder: Any, prefix: str) -> None:
        for child in _each(_opt(folder, "Folders")):
            if _opt(child, "DefaultItemType", OL_MAIL_ITEM_FOLDER) != OL_MAIL_ITEM_FOLDER:
                continue
            path = prefix + _text(_opt(child, "Name", ""))
            paths.append(path)
            walk(child, path + "/")

    walk(account.DeliveryStore.GetRootFolder(), "")
    return paths


def _resolve_folders(store: Any, entries: list[str], where: str) -> list[tuple[Any, str]]:
    """The configured folders as `(folder, kind)`, each folder once.

    `Sent Items` and `Inbox` (the first segment of an entry) are the store's own default folders,
    whatever language Outlook shows them in; any other entry is a path from the store root. A
    trailing `/*` means every subfolder, recursively (`Inbox/*`), and not the folder itself.
    """
    sent = store.GetDefaultFolder(OL_FOLDER_SENT_MAIL)
    inbox = store.GetDefaultFolder(OL_FOLDER_INBOX)
    sent_id = _opt(sent, "EntryID")
    root = None
    found: list[tuple[Any, str]] = []
    seen: set[Any] = set()

    def add(folder: Any, kind: str) -> None:
        folder_id = _opt(folder, "EntryID")
        key = folder_id if folder_id is not None else id(folder)
        if key in seen:
            return
        seen.add(key)
        found.append((folder, "sent" if kind == "sent" or (sent_id and folder_id == sent_id) else "received"))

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
            folder, kind = sent, "sent"
        elif first == "inbox":
            folder = inbox
        else:
            if root is None:
                root = store.GetRootFolder()
            folder = _child(root, parts[0].strip())
        for part in parts[1:]:
            folder = _child(folder, part.strip()) if folder is not None else None
        if folder is None:
            raise TargetUnavailable(where, f"folder {entry!r} not found")
        if recursive:
            for child in _descendants(folder):
                add(child, kind)
        else:
            add(folder, kind)
    return found


# --- reading ------------------------------------------------------------------------------


def _dasl_time(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _dasl_between(low_prop: str, high_prop: str, start: datetime, end: datetime) -> str:
    """`@SQL=` filter for items whose [low, high] overlaps [start, end], in UTC."""
    return (
        f"@SQL=\"{low_prop}\" < '{_dasl_time(end + _QUERY_MARGIN)}' "
        f"AND \"{high_prop}\" > '{_dasl_time(start - _QUERY_MARGIN)}'"
    )


class _Unreadable:
    """How many items a read left out because Outlook failed on them (not because they were not mail)."""

    def __init__(self) -> None:
        self.count = 0

    def add(self, exc: BaseException) -> None:
        if not isinstance(exc, AttributeError):  # no such field: the item is not mail or not an appointment
            self.count += 1


def _is_mail(obj: Any) -> bool:
    """True for a real mail item: no MessageClass, or one that starts with IPM.Note (SMIME ones included).

    A failed MessageClass read counts the item as mail: it fails open on purpose, and `com_mail_to_record`
    still skips an item that lacks the mail fields.
    """
    message_class = _opt(obj, "MessageClass", "")
    return not isinstance(message_class, str) or not message_class or message_class.lower().startswith("ipm.note")


def _read_mail(
    folder: Any, kind: str, period: Period, local_tz: tzinfo, skip: tuple[type[BaseException], ...],
    unreadable: _Unreadable | None = None,
) -> list[MailRecord]:
    column = "urn:schemas:httpmail:date" if kind == "sent" else "urn:schemas:httpmail:datereceived"
    query = _dasl_between(column, column, period.start, period.end)
    records = []
    for obj in _each(folder.Items.Restrict(query)):
        if not _is_mail(obj):
            continue  # a meeting request or response, a task request, a recall: it has mail fields but is not mail
        try:
            record = com_mail_to_record(obj, kind, local_tz)
        except skip as exc:
            if unreadable is not None:
                unreadable.add(exc)
            continue  # a report item lacks the mail fields
        if period.start <= record.when < period.end:
            records.append(record)
    return records


def _read_events(
    folder: Any, start: datetime, end: datetime, local_tz: tzinfo, skip: tuple[type[BaseException], ...],
    unreadable: _Unreadable | None = None,
) -> list[EventRecord]:
    items = folder.Items
    items.IncludeRecurrences = True
    items.Sort("[Start]")  # IncludeRecurrences takes effect only on a sorted collection
    query = _dasl_between("urn:schemas:calendar:dtstart", "urn:schemas:calendar:dtend", start, end)
    events = []
    for obj in _each(items.Restrict(query)):
        try:
            event = com_event_to_record(obj, local_tz)
        except skip as exc:
            if unreadable is not None:
                unreadable.add(exc)
            continue
        if start <= event.start < end:
            events.append(event)
    return events


def read_mailbox(
    namespace: Any,
    mailbox: dict,
    client: str,
    period: Period,
    ctx: RunContext,
    local_tz: tzinfo,
) -> list[Item]:
    """The items of one mailbox. Raises TargetUnavailable when its account or folders are missing."""
    name, address = mailbox["name"], mailbox["address"]
    account = _find_account(namespace, address)
    if account is None:
        raise TargetUnavailable(name, f"account {address} not in Outlook")
    com_errors = _com_errors()
    skip = (AttributeError, TypeError, ValueError, *com_errors)
    unreadable = _Unreadable()
    try:
        store = account.DeliveryStore
        folders = _resolve_folders(store, list(mailbox.get("folders") or []), name)
        records: dict[str, MailRecord] = {}
        for folder, kind in folders:
            for record in _read_mail(folder, kind, period, local_tz, skip, unreadable):
                records.setdefault(record.id, record)
        items = [
            mail_to_item(rec, kind, flags, client, name, BACKEND)
            for rec, kind, flags in select_mail(list(records.values()), [address])
        ]
        if mailbox.get("calendar", True):
            # A calendar failure must not throw away the mail already read: warn and go on.
            try:
                calendar = store.GetDefaultFolder(OL_FOLDER_CALENDAR)
                events = _read_events(calendar, period.start, period.end, local_tz, skip, unreadable)
                calendar_items = events_to_items(events, client, name, False, BACKEND)
                upcoming_end = (ctx.upcoming_end or {}).get(client)
                if upcoming_end is not None and ctx.now < upcoming_end:
                    known = {e.id for e in events}
                    ahead = [
                        e
                        for e in _read_events(calendar, ctx.now, upcoming_end, local_tz, skip, unreadable)
                        if e.id not in known
                    ]
                    calendar_items += events_to_items(ahead, client, name, True, BACKEND)
                items += calendar_items
            except com_errors as exc:
                print(
                    f"WARNING: the calendar of {name} could not be read ({exc}); its mail was read",
                    file=sys.stderr,
                )
    except com_errors as exc:
        raise TargetUnavailable(name, f"Outlook error: {exc}") from exc
    if unreadable.count:
        print(
            f"WARNING: {unreadable.count} items of {name} could not be read by Outlook and were left out",
            file=sys.stderr,
        )
    return items


def _open_namespace() -> Any:
    """The MAPI namespace of the running (or started) classic Outlook."""
    if sys.platform != "win32":
        raise SourceUnavailable("not Windows")
    try:
        import win32com.client  # type: ignore[import-not-found]
    except ImportError:
        raise SourceUnavailable("pywin32 not installed") from None
    try:
        return win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")
    except Exception:  # noqa: BLE001 - the new Outlook, or none installed, fails here
        raise SourceUnavailable("classic Outlook not available") from None


def _local_zone() -> tzinfo:
    try:
        return client_tz({})
    except Exception as exc:  # noqa: BLE001
        raise SourceUnavailable(f"cannot determine the machine time zone: {exc}") from exc


def probe(cfg: dict, client: str, client_cfg: dict) -> list[SourceState]:
    """Ready for each mailbox whose account is in the running (or started) classic Outlook profile.

    Checks the platform, `pywin32`, and the Outlook dispatch, then the account; reads no mail.
    """
    try:
        namespace = _open_namespace()
    except SourceUnavailable as exc:
        return [SourceState(BACKEND, client, "", "skipped", 0, exc.reason)]
    states = []
    for mailbox in _mailboxes(client_cfg):
        try:
            account = _find_account(namespace, mailbox["address"])
        except _com_errors() as exc:
            states.append(SourceState(BACKEND, client, mailbox["name"], "skipped", 0, f"Outlook error: {exc}"))
            continue
        if account is None:
            states.append(SourceState(
                BACKEND, client, mailbox["name"], "skipped", 0, f"account {mailbox['address']} not in Outlook"
            ))
        else:
            states.append(SourceState(BACKEND, client, mailbox["name"], "ok"))
    return states


def mailbox_folder_paths(address: str) -> list[str]:
    """The folder paths of the account in the running Outlook, for `config.py mailbox folders`.

    Raises SourceUnavailable (no Outlook) or TargetUnavailable (no such account, or an Outlook error).
    """
    namespace = _open_namespace()
    try:
        return folder_paths(namespace, address)
    except _com_errors() as exc:
        raise TargetUnavailable(address, f"Outlook error: {exc}") from exc


def collect_outlook_desktop(
    cfg: dict, client: str, client_cfg: dict, period: Period, ctx: RunContext
) -> TargetIterator:
    """Mail and calendar of the client's `outlook-desktop` mailboxes, one target per mailbox.

    Teams is not read: classic Outlook cannot, and the agent covers it with the Microsoft 365
    connector (`references/connectors.md`).
    """
    namespace = _open_namespace()
    local_tz = _local_zone()
    return TargetIterator(
        (mb["name"], partial(read_mailbox, namespace, mb, client, period, ctx, local_tz))
        for mb in _mailboxes(client_cfg)
    )
