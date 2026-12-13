import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import collect
from ws.sources import CONFIGURED, READERS, outlook_com
from ws.sources.base import RunContext, SourceUnavailable, TargetUnavailable
from ws.period import Period

CAIRO = ZoneInfo("Africa/Cairo")
TORONTO = ZoneInfo("America/Toronto")
PR = outlook_com.PR_SMTP_ADDRESS


class Fake:
    """A plain object with COM attribute names."""

    def __init__(self, **attrs):
        self.__dict__.update(attrs)


class Props:
    def __init__(self, values):
        self.values = values

    def GetProperty(self, tag):
        if tag not in self.values:
            raise RuntimeError("property not found")
        return self.values[tag]


class Entry(Fake):
    """An AddressEntry. exchange: (user smtp | None, PR_SMTP_ADDRESS value | None)."""

    def __init__(self, address, exchange=None, prop=None, **kw):
        super().__init__(Address=address, **kw)
        self._exchange, self._prop = exchange, prop
        self.PropertyAccessor = Props({PR: prop} if prop else {})

    def GetExchangeUser(self):
        return Fake(PrimarySmtpAddress=self._exchange) if self._exchange else None


def exchange_entry(smtp=None, prop=None):
    return Entry("/O=EXCHANGELABS/OU=EXCHANGE ADMINISTRATIVE GROUP/CN=RECIPIENTS/CN=" + (smtp or prop or "x"),
                 exchange=smtp, prop=prop)


def recipient(entry, kind=1):
    return Fake(AddressEntry=entry, Type=kind, Address=entry.Address)


def mail(entry_id="E1", subject="Build", sent=None, received=None, sender="a@woodgrove.com",
         recipients=(), conv="C1", importance=1, flag=0, sender_entry=None):
    when = sent or received or datetime(2026, 12, 8, 10, 0)
    return Fake(
        EntryID=entry_id, Subject=subject, SentOn=when, ReceivedTime=when, SenderEmailAddress=sender,
        Sender=sender_entry if sender_entry is not None else Entry(sender), Recipients=list(recipients),
        ConversationID=conv, Importance=importance, FlagStatus=flag,
    )


def appointment(entry_id="A1", subject="Standup", start=None, end=None, response=3, busy=2, status=1,
                all_day=False, recipients=(), organizer=None, recurring=False):
    start = start or datetime(2026, 12, 8, 9, 0)
    return Fake(
        EntryID=entry_id, Subject=subject, Start=start, End=end or start + timedelta(minutes=30),
        AllDayEvent=all_day, ResponseStatus=response, BusyStatus=busy, MeetingStatus=status,
        Recipients=list(recipients), IsRecurring=recurring,
        GetOrganizer=lambda: organizer if organizer is not None else Entry("boss@woodgrove.com"),
    )


# --- converters ---------------------------------------------------------------------------


def test_naive_times_become_local_aware():
    record = outlook_com.com_mail_to_record(mail(sent=datetime(2026, 12, 8, 1, 30)), "sent", CAIRO)
    assert record.when.utcoffset() == timedelta(hours=2)
    assert record.when.tzinfo is CAIRO and (record.when.hour, record.when.minute) == (1, 30)
    summer = outlook_com.com_mail_to_record(mail(sent=datetime(2026, 7, 8, 1, 30)), "sent", TORONTO)
    assert summer.when.utcoffset() == timedelta(hours=-4)
    event = outlook_com.com_event_to_record(appointment(start=datetime(2026, 12, 8, 9, 0)), TORONTO)
    assert event.start.utcoffset() == timedelta(hours=-5) and event.end.tzinfo is TORONTO


def test_com_times_labeled_with_another_zone_keep_the_wall_clock():
    labeled = datetime(2026, 12, 8, 1, 30, tzinfo=timezone.utc)
    record = outlook_com.com_mail_to_record(mail(received=labeled), "received", CAIRO)
    assert record.when == datetime(2026, 12, 8, 1, 30, tzinfo=CAIRO)


def test_sent_uses_senton_and_received_uses_receivedtime():
    obj = mail()
    obj.SentOn, obj.ReceivedTime = datetime(2026, 12, 8, 9), datetime(2026, 12, 8, 11)
    assert outlook_com.com_mail_to_record(obj, "sent", CAIRO).when.hour == 9
    assert outlook_com.com_mail_to_record(obj, "received", CAIRO).when.hour == 11


def test_mail_fields():
    obj = mail(entry_id="ID9", subject="  PMNV-1 build ", conv="CV", importance=2, flag=2,
               recipients=[recipient(Entry("To@X.com")), recipient(Entry("cc@x.com"), 2),
                           recipient(Entry("bcc@x.com"), 3)])
    record = outlook_com.com_mail_to_record(obj, "received", CAIRO)
    assert (record.id, record.folder, record.subject) == ("ID9", "received", "PMNV-1 build")
    assert (record.to, record.cc) == (["to@x.com"], ["cc@x.com"])
    assert (record.conversation_id, record.importance, record.flagged) == ("CV", 2, True)
    assert outlook_com.com_mail_to_record(mail(flag=1, conv=""), "sent", CAIRO).flagged is False
    assert outlook_com.com_mail_to_record(mail(conv=""), "sent", CAIRO).conversation_id is None


def test_exchange_sender_resolved():
    sender = exchange_entry(smtp="a@woodgrove.com")
    obj = mail(sender="/O=EXCHANGELABS/OU=X/CN=RECIPIENTS/CN=abc", sender_entry=sender)
    assert outlook_com.com_mail_to_record(obj, "received", CAIRO).sender == "a@woodgrove.com"


def test_exchange_sender_via_property_and_unresolvable():
    via_property = mail(sender_entry=exchange_entry(prop="B@Fabrikam.com"))
    assert outlook_com.com_mail_to_record(via_property, "received", CAIRO).sender == "b@fabrikam.com"
    nothing = mail(sender="/O=EXCHANGELABS/CN=gone", sender_entry=exchange_entry())
    assert outlook_com.com_mail_to_record(nothing, "received", CAIRO).sender == ""


def test_smtp_sender_without_entry_uses_sender_email_address():
    obj = mail(sender="Plain@Example.com")
    obj.Sender = None
    assert outlook_com.com_mail_to_record(obj, "received", CAIRO).sender == "plain@example.com"


def test_exchange_recipients_and_attendees_resolved():
    to = recipient(exchange_entry(smtp="to@woodgrove.com"), 1)
    cc = recipient(exchange_entry(prop="cc@woodgrove.com"), 2)  # GetExchangeUser() is None
    lost = recipient(exchange_entry(), 1)  # resolves to nothing: dropped (R8)
    record = outlook_com.com_mail_to_record(mail(recipients=[to, cc, lost]), "sent", CAIRO)
    assert (record.to, record.cc) == (["to@woodgrove.com"], ["cc@woodgrove.com"])

    organizer = exchange_entry(smtp="boss@woodgrove.com")
    attendees = [
        recipient(exchange_entry(smtp="one@woodgrove.com"), 1),
        recipient(exchange_entry(prop="two@woodgrove.com"), 2),
        recipient(Entry("room@woodgrove.com"), 3),
        recipient(exchange_entry(), 1),
    ]
    event = outlook_com.com_event_to_record(appointment(organizer=organizer, recipients=attendees), CAIRO)
    assert event.organizer == "boss@woodgrove.com"
    assert event.attendees == ["one@woodgrove.com", "two@woodgrove.com"]


def test_recipient_without_address_entry_falls_back_to_its_address():
    bare = Fake(Type=1, Address='"Bob" <Bob@X.com>')
    record = outlook_com.com_mail_to_record(mail(recipients=[bare]), "sent", CAIRO)
    assert record.to == ["bob@x.com"]


def test_smtp_address_cases():
    assert outlook_com.smtp_address(None) is None
    assert outlook_com.smtp_address(Entry("Alex.Morgan@Woodgrove.com")) == "alex.morgan@woodgrove.com"
    assert outlook_com.smtp_address(exchange_entry(smtp="x@y.com", prop="other@y.com")) == "x@y.com"


def test_organizer_falls_back_to_the_organizer_recipient():
    obj = appointment(recipients=[recipient(Entry("org@woodgrove.com"), 0), recipient(Entry("me@woodgrove.com"), 1)])
    obj.GetOrganizer = lambda: None
    event = outlook_com.com_event_to_record(obj, CAIRO)
    assert event.organizer == "org@woodgrove.com" and event.attendees == ["me@woodgrove.com"]


def test_non_meeting_appointment_counts():
    event = outlook_com.com_event_to_record(appointment(status=0, response=0), CAIRO)
    assert event.response == "organizer"
    from ws.mail import counts_as_meeting

    assert counts_as_meeting(event)


@pytest.mark.parametrize(
    "response,expected",
    [(1, "organizer"), (2, "tentative"), (3, "accepted"), (4, "declined"), (0, "none"), (5, "none")],
)
def test_response_status_mapping(response, expected):
    assert outlook_com.com_event_to_record(appointment(response=response), CAIRO).response == expected


@pytest.mark.parametrize(
    "busy,expected", [(0, "free"), (1, "tentative"), (2, "busy"), (3, "oof"), (4, "elsewhere")]
)
def test_busy_status_mapping(busy, expected):
    assert outlook_com.com_event_to_record(appointment(busy=busy), CAIRO).show_as == expected


def test_canceled_all_day_and_recurring_id():
    assert outlook_com.com_event_to_record(appointment(status=5), CAIRO).canceled is True
    assert outlook_com.com_event_to_record(appointment(status=7), CAIRO).canceled is True
    assert outlook_com.com_event_to_record(appointment(status=1), CAIRO).canceled is False
    assert outlook_com.com_event_to_record(appointment(all_day=True), CAIRO).all_day is True
    first = outlook_com.com_event_to_record(appointment(recurring=True, start=datetime(2026, 12, 8, 9)), CAIRO)
    second = outlook_com.com_event_to_record(appointment(recurring=True, start=datetime(2026, 12, 9, 9)), CAIRO)
    assert first.id == "A1:20261208T070000Z" and second.id != first.id
    assert outlook_com.com_event_to_record(appointment(), CAIRO).id == "A1"


# --- the reader against a fake profile ----------------------------------------------------


class Items:
    def __init__(self, objs):
        self.objs = list(objs)
        self.queries = []
        self.sorted_by = None
        self.IncludeRecurrences = False

    def Sort(self, prop):
        self.sorted_by = prop

    def Restrict(self, query):
        self.queries.append((query, self.sorted_by, self.IncludeRecurrences))
        return list(self.objs)

    def __iter__(self):
        return iter(self.objs)


class Folder:
    def __init__(self, name, objs=(), children=(), entry_id=None, item_type=0):
        self.Name, self.Items, self.Folders = name, Items(objs), list(children)
        self.EntryID = entry_id or f"F-{name}"
        self.DefaultItemType = item_type


class Store:
    def __init__(self, sent, inbox, calendar, root_children=()):
        self.defaults = {5: sent, 6: inbox, 9: calendar}
        self.root = Folder("root", children=root_children)

    def GetDefaultFolder(self, kind):
        return self.defaults[kind]

    def GetRootFolder(self):
        return self.root


class Namespace:
    def __init__(self, accounts):
        self.Accounts = accounts

    def GetDefaultFolder(self, kind):
        raise AssertionError("the default store must never be read")


def account(address, store):
    return Fake(SmtpAddress=address, DeliveryStore=store)


def day(hour, d=8):
    return datetime(2026, 12, d, hour, 0)


def sent_mail(entry_id, subject, hour, conv):
    return mail(entry_id, subject, sent=day(hour), conv=conv, recipients=[recipient(Entry("to@x.com"))])


def inbox_mail(entry_id, subject, hour, conv=None, **kw):
    return mail(entry_id, subject, received=day(hour), sender="peer@x.com", conv=conv, **kw)


PERIOD = Period(
    datetime(2026, 12, 7, tzinfo=CAIRO), datetime(2026, 12, 12, tzinfo=CAIRO), CAIRO, []
)
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def ctx(upcoming=None):
    return RunContext(run_dir=None, deep=False, now=NOW, upcoming_end=upcoming)


def mailbox(name, address, **kw):
    return {"name": name, "address": address, "backend": "outlook-desktop",
            "folders": ["Sent Items", "Inbox", "Inbox/*"], "teams": True, "calendar": True, **kw}


def run(monkeypatch, namespace, mailboxes, client="woodgrove", context=None):
    monkeypatch.setattr(outlook_com, "open_namespace", lambda: namespace)
    monkeypatch.setattr(outlook_com, "_local_zone", lambda: CAIRO)
    client_cfg = {"mailboxes": mailboxes}
    return collect.run_reader(
        outlook_com.collect_outlook_desktop, "outlook-desktop", {}, client, client_cfg, PERIOD,
        context or ctx(),
    )


def two_account_namespace():
    woodgrove = Store(
        Folder("Sent Items", [sent_mail("v-s1", "Woodgrove build", 10, "CV1")]),
        Folder("Inbox", [inbox_mail("v-r1", "RE: Woodgrove build", 11, "CV1")]),
        Folder("Calendar", [appointment("v-a1", "Woodgrove standup")]),
    )
    fabrikam = Store(
        Folder("Sent Items", [sent_mail("f-s1", "Fabrikam build", 10, "CF1")]),
        Folder("Inbox", [inbox_mail("f-r1", "Re: Fabrikam build", 11, "CF1"), inbox_mail("f-r2", "Lunch", 12)]),
        Folder("Calendar", [appointment("f-a1", "Fabrikam standup")]),
    )
    return Namespace([account("alex@woodgrove.com", woodgrove), account("Alex@Fabrikam.com", fabrikam)]), woodgrove, fabrikam


def test_account_store_used(monkeypatch):
    namespace, woodgrove, fabrikam = two_account_namespace()
    states, items = run(monkeypatch, namespace, [mailbox("fabrikam", "alex@fabrikam.com")], client="fabrikam")
    assert [(s.target, s.status, s.count) for s in states] == [("fabrikam", "ok", 3)]
    assert {i.id for i in items} == {"outlook:fabrikam:f-s1", "outlook:fabrikam:f-r1", "outlook:fabrikam:f-a1"}
    assert all(i.client == "fabrikam" and i.source == "outlook-desktop" for i in items)
    assert woodgrove.defaults[5].Items.queries == [] and woodgrove.defaults[6].Items.queries == []
    assert woodgrove.defaults[9].Items.queries == []
    states, items = run(monkeypatch, namespace, [mailbox("work", "alex@woodgrove.com")])
    assert {i.id for i in items} == {"outlook:work:v-s1", "outlook:work:v-r1", "outlook:work:v-a1"}


def test_account_not_in_outlook_is_skipped_per_target(monkeypatch):
    namespace, _, _ = two_account_namespace()
    states, items = run(monkeypatch, namespace, [mailbox("gone", "nobody@x.com"), mailbox("work", "alex@woodgrove.com")])
    assert [(s.target, s.status, s.reason) for s in states] == [
        ("gone", "skipped", "account nobody@x.com not in Outlook"),
        ("work", "ok", None),
    ]
    assert items


def test_only_outlook_desktop_mailboxes_are_read(monkeypatch):
    namespace, _, _ = two_account_namespace()
    graph = {**mailbox("g", "alex@woodgrove.com"), "backend": "graph"}
    states, items = run(monkeypatch, namespace, [graph])
    assert states == [] and items == []
    assert outlook_com.configured({"mailboxes": [graph]}) is False
    assert outlook_com.configured({"mailboxes": [graph, mailbox("w", "a@b.com")]}) is True
    assert outlook_com.configured({}) is False


def test_dasl_filters_are_utc_and_the_period_is_applied_exactly(monkeypatch):
    sent = Folder("Sent Items", [
        sent_mail("in", "Inside", 10, "C1"),
        mail("early", "Early", sent=datetime(2026, 12, 6, 23, 0), conv="C2"),
        mail("late", "Late", sent=datetime(2026, 12, 12, 0, 30), conv="C3"),
    ])
    store = Store(sent, Folder("Inbox"), Folder("Calendar"))
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com")])
    assert [i.id for i in items] == ["outlook:m:in"]
    query, _, _ = sent.Items.queries[0]
    # period.start is 2026-12-07 00:00 Cairo = 2026-12-06 22:00 UTC; the window is widened by a day
    assert query.startswith('@SQL="urn:schemas:httpmail:date" < ')
    assert "> '2026-12-05 22:00:00'" in query and "< '2026-12-12 22:00:00'" in query
    inbox_query = store.defaults[6].Items.queries
    assert inbox_query[0][0].startswith('@SQL="urn:schemas:httpmail:datereceived" < ')


def test_calendar_uses_recurrences_sorted_before_restrict(monkeypatch):
    calendar = Folder("Calendar", [appointment("a", "Standup"), appointment("b", "Declined", response=4)])
    store = Store(Folder("Sent Items"), Folder("Inbox"), calendar)
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com")])
    assert [i.title for i in items] == ["Standup"]
    query, sorted_by, recurrences = calendar.Items.queries[0]
    assert sorted_by == "[Start]" and recurrences is True
    assert '"urn:schemas:calendar:dtstart" <' in query and '"urn:schemas:calendar:dtend" >' in query


def test_calendar_can_be_turned_off(monkeypatch):
    calendar = Folder("Calendar", [appointment("a")])
    store = Store(Folder("Sent Items"), Folder("Inbox"), calendar)
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com", calendar=False)])
    assert items == [] and calendar.Items.queries == []


def test_upcoming_events_are_read_ahead_and_flagged(monkeypatch):
    end = NOW + timedelta(days=3)
    calendar = Folder("Calendar", [
        appointment("past", "Past", start=datetime(2026, 12, 8, 9)),
        appointment("ahead", "Ahead", start=datetime(2026, 12, 12, 16)),   # 14:00 UTC, inside the window
        appointment("beyond", "Beyond", start=datetime(2026, 12, 20, 16)),
        appointment("declined", "Declined ahead", start=datetime(2026, 12, 12, 17), response=4),
    ])
    store = Store(Folder("Sent Items"), Folder("Inbox"), calendar)
    namespace = Namespace([account("a@x.com", store)])
    states, items = run(monkeypatch, namespace, [mailbox("m", "a@x.com")], context=ctx({"woodgrove": end}))
    assert {i.title: i.flags for i in items} == {"Past": [], "Ahead": ["upcoming"]}
    assert len(calendar.Items.queries) == 2
    # a context with no window for the client reads only the period (one query)
    calendar.Items.queries.clear()
    states, items = run(monkeypatch, namespace, [mailbox("m", "a@x.com")])
    assert [i.title for i in items] == ["Past"] and len(calendar.Items.queries) == 1
    # another client's window does not apply
    states, items = run(monkeypatch, namespace, [mailbox("m", "a@x.com")], context=ctx({"other": end}))
    assert [i.title for i in items] == ["Past"]


def test_upcoming_does_not_repeat_an_event_the_period_has(monkeypatch):
    straddling = appointment("e", "Straddle", start=datetime(2026, 12, 11, 15))  # 13:00 UTC, after NOW
    store = Store(Folder("Sent Items"), Folder("Inbox"), Folder("Calendar", [straddling]))
    period = Period(PERIOD.start, datetime(2026, 12, 14, tzinfo=CAIRO), CAIRO, [])
    monkeypatch.setattr(outlook_com, "open_namespace", lambda: Namespace([account("a@x.com", store)]))
    monkeypatch.setattr(outlook_com, "_local_zone", lambda: CAIRO)
    states, items = collect.run_reader(
        outlook_com.collect_outlook_desktop, "outlook-desktop", {}, "woodgrove",
        {"mailboxes": [mailbox("m", "a@x.com")]}, period, ctx({"woodgrove": NOW + timedelta(days=2)}),
    )
    assert [(i.title, i.flags) for i in items] == [("Straddle", [])]


def test_folders_inbox_star_is_recursive_and_other_paths_start_at_the_root(monkeypatch):
    deep = Folder("Deep", [inbox_mail("m-deep", "Deep", 10, importance=2)])
    sub = Folder("Clients", [inbox_mail("m-sub", "Sub", 10, importance=2)], children=[deep])
    inbox = Folder("Inbox", [inbox_mail("m-in", "In", 10, importance=2)], children=[sub])
    archive = Folder("Archive", children=[Folder("2026", [inbox_mail("m-arch", "Arch", 10, importance=2)])])
    store = Store(Folder("Sent Items", [sent_mail("m-sent", "Out", 9, "C")]), inbox, Folder("Calendar"), [inbox, archive])
    namespace = Namespace([account("a@x.com", store)])
    default = mailbox("m", "a@x.com")
    ids = lambda items: {i.id.split(":")[-1] for i in items}  # noqa: E731
    states, items = run(monkeypatch, namespace, [default])
    assert ids(items) == {"m-sent", "m-in", "m-sub", "m-deep"}
    only_sub = {**default, "folders": ["Inbox/Clients", "Archive/2026", "archive/2026"]}
    states, items = run(monkeypatch, namespace, [only_sub])
    assert ids(items) == {"m-sub", "m-arch"}
    states, items = run(monkeypatch, namespace, [{**default, "folders": ["Inbox/*"]}])
    assert ids(items) == {"m-sub", "m-deep"}
    # an entry listed twice, or covered by another, is read once
    states, items = run(monkeypatch, namespace, [{**default, "folders": ["Inbox", "Inbox", "inbox/Clients/*"]}])
    assert sorted(ids(items)) == ["m-deep", "m-in"]


def test_a_sent_folder_by_another_name_is_still_sent(monkeypatch):
    sent = Folder("Gesendete Elemente", [sent_mail("s", "Out", 9, "C")])
    store = Store(sent, Folder("Inbox"), Folder("Calendar"), [sent])
    states, items = run(
        monkeypatch, Namespace([account("a@x.com", store)]),
        [{**mailbox("m", "a@x.com"), "folders": ["Gesendete Elemente"]}],
    )
    assert [i.kind for i in items] == ["email_sent"]


def test_missing_folder_skips_the_mailbox_with_a_reason(monkeypatch):
    store = Store(Folder("Sent Items"), Folder("Inbox"), Folder("Calendar"))
    states, items = run(
        monkeypatch, Namespace([account("a@x.com", store)]),
        [{**mailbox("m", "a@x.com"), "folders": ["Inbox", "Nope/Missing"]}],
    )
    assert [(s.status, s.reason) for s in states] == [("skipped", "folder 'Nope/Missing' not found")]
    assert items == []


def test_items_that_are_not_mail_are_skipped(monkeypatch):
    report = Fake(EntryID="rep")  # a report item: no SentOn, no ReceivedTime
    inbox = Folder("Inbox", [report, inbox_mail("ok", "Urgent", 10, importance=2)])
    store = Store(Folder("Sent Items"), inbox, Folder("Calendar", [Fake(EntryID="x")]))
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com")])
    assert [i.id for i in items] == ["outlook:m:ok"]


def test_meeting_responses_and_other_non_mail_in_sent_items_are_not_mail(monkeypatch):
    def with_class(item, message_class):
        item.MessageClass = message_class
        return item

    folder = Folder("Sent Items", [
        with_class(sent_mail("s1", "Real mail", 10, "C1"), "IPM.Note"),
        with_class(sent_mail("s2", "Accepted: Standup", 11, "C2"), "IPM.Schedule.Meeting.Resp.Pos"),
        with_class(sent_mail("s3", "Task", 12, "C3"), "IPM.TaskRequest"),
        with_class(sent_mail("s4", "Signed mail", 13, "C4"), "ipm.note.smime"),
        sent_mail("s5", "No class", 14, "C5"),  # an item without a MessageClass still counts
    ])
    records = outlook_com._read_mail(folder, "sent", PERIOD, CAIRO, (AttributeError,))
    assert sorted(r.subject for r in records) == ["No class", "Real mail", "Signed mail"]


class FakeComError(Exception):
    """Stands in for pywintypes.com_error, which exists only where pywin32 is installed."""


class BrokenItems(Items):
    def Restrict(self, query):
        raise FakeComError("calendar store offline")


def test_a_calendar_error_keeps_the_mail_already_read(monkeypatch, capsys):
    monkeypatch.setattr(outlook_com, "com_errors", lambda: (FakeComError,))
    calendar = Folder("Calendar")
    calendar.Items = BrokenItems([])
    store = Store(Folder("Sent Items", [sent_mail("s1", "Build", 10, "C1")]), Folder("Inbox"), calendar)
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com")])
    assert [(s.status, s.count) for s in states] == [("ok", 1)]
    assert [i.id for i in items] == ["outlook:m:s1"]
    err = capsys.readouterr().err
    assert err.startswith("WARNING:") and "calendar" in err and "m" in err and "calendar store offline" in err


def test_a_mail_error_still_skips_the_mailbox(monkeypatch):
    monkeypatch.setattr(outlook_com, "com_errors", lambda: (FakeComError,))
    inbox = Folder("Inbox")
    inbox.Items = BrokenItems([])
    store = Store(Folder("Sent Items"), inbox, Folder("Calendar"))
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com")])
    assert items == [] and states[0].status == "skipped" and "Outlook error" in states[0].reason


def test_items_that_cannot_be_read_are_counted_in_a_warning(monkeypatch, capsys):
    monkeypatch.setattr(outlook_com, "com_errors", lambda: (FakeComError,))
    broken = Fake(EntryID="bad")

    class Raises:
        def __getattr__(self, name):
            raise FakeComError("item moved")

    inbox = Folder("Inbox", [Raises(), Fake(EntryID="report"), inbox_mail("ok", "Urgent", 10, importance=2)])
    store = Store(Folder("Sent Items"), inbox, Folder("Calendar", [Raises()]))
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com")])
    assert [i.id for i in items] == ["outlook:m:ok"]
    err = capsys.readouterr().err
    assert "WARNING:" in err and "2 items" in err and "could not be read" in err  # one mail, one appointment
    assert "report" not in err  # an item that is simply not mail is expected, and silent


def test_teams_is_not_read_and_leaves_no_state(monkeypatch):
    store = Store(Folder("Sent Items"), Folder("Inbox"), Folder("Calendar"))
    states, items = run(
        monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com", teams=True)]
    )
    assert [s.target for s in states] == ["m"] and items == []


def test_items_pass_the_schema_with_bare_people(monkeypatch):
    from ws.items import item_from_dict
    from dataclasses import asdict

    sender = exchange_entry(smtp="Boss@Woodgrove.com")
    inbox = Folder("Inbox", [mail("r", "Please PMNV-5", received=day(10), conv="C", importance=2,
                                  sender_entry=sender, recipients=[recipient(exchange_entry())])])
    store = Store(Folder("Sent Items"), inbox, Folder("Calendar"))
    states, items = run(monkeypatch, Namespace([account("a@x.com", store)]), [mailbox("m", "a@x.com")])
    assert items[0].people == ["boss@woodgrove.com"] and items[0].refs == ["PMNV-5"]
    assert item_from_dict(asdict(items[0])) == items[0]


def test_folder_paths(monkeypatch):
    clients = Folder("Clients", children=[Folder("Acme")])
    inbox = Folder("Inbox", children=[clients])
    store = Store(Folder("Sent Items"), inbox, Folder("Calendar"),
                  [inbox, Folder("Sent Items"), Folder("Calendar", item_type=1), Folder("Contacts", item_type=2)])
    namespace = Namespace([account("A@x.com", store)])
    assert outlook_com.folder_paths(namespace, "a@X.com") == ["Inbox", "Inbox/Clients", "Inbox/Clients/Acme", "Sent Items"]
    with pytest.raises(TargetUnavailable) as err:
        outlook_com.folder_paths(namespace, "nobody@x.com")
    assert err.value.reason == "account nobody@x.com not in Outlook"


# --- availability -------------------------------------------------------------------------


def reader_state(**client_cfg):
    cfg = client_cfg or {"mailboxes": [mailbox("m", "a@x.com")]}
    return collect.run_reader(
        outlook_com.collect_outlook_desktop, "outlook-desktop", {}, "woodgrove", cfg, PERIOD, ctx()
    )[0]


def test_not_windows_skips(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    states = reader_state()
    assert [(s.status, s.reason) for s in states] == [("skipped", "not Windows")]


def test_pywin32_missing_skips(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "win32com", None)
    monkeypatch.setitem(sys.modules, "win32com.client", None)
    assert [(s.status, s.reason) for s in reader_state()] == [("skipped", "pywin32 not installed")]


def test_dispatch_failure_skips(monkeypatch):
    def dispatch(name):
        raise OSError("Invalid class string")

    monkeypatch.setattr(sys, "platform", "win32")
    fake_client = Fake(Dispatch=dispatch)
    monkeypatch.setitem(sys.modules, "win32com", Fake(client=fake_client))
    monkeypatch.setitem(sys.modules, "win32com.client", fake_client)
    assert [(s.status, s.reason) for s in reader_state()] == [("skipped", "classic Outlook not available")]


def test_dispatch_success_reads_through_the_namespace(monkeypatch):
    namespace, _, _ = two_account_namespace()
    app = Fake(GetNamespace=lambda kind: namespace if kind == "MAPI" else None)
    fake_client = Fake(Dispatch=lambda name: app if name == "Outlook.Application" else None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "win32com", Fake(client=fake_client))
    monkeypatch.setitem(sys.modules, "win32com.client", fake_client)
    monkeypatch.setattr(outlook_com, "_local_zone", lambda: CAIRO)
    states, items = collect.run_reader(
        outlook_com.collect_outlook_desktop, "outlook-desktop", {}, "woodgrove",
        {"mailboxes": [mailbox("work", "alex@woodgrove.com")]}, PERIOD, ctx(),
    )
    assert states[0].status == "ok" and len(items) == 3


def test_module_imports_without_win32com():
    """Import the module in a fresh interpreter where win32com and pywintypes cannot be imported."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "for name in ('win32com', 'win32com.client', 'pywintypes', 'pythoncom'):\n"
        "    sys.modules[name] = None\n"  # None makes `import name` raise ImportError
        "sys.path.insert(0, sys.argv[1])\n"
        "from ws.sources import outlook_com\n"
        "assert outlook_com.com_errors() == ()\n"
        "print('imported')\n"
    )
    scripts = str(Path(outlook_com.__file__).resolve().parents[2])
    result = subprocess.run([sys.executable, "-c", code, scripts], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "imported"


def test_registered_in_the_order():
    assert list(READERS) == ["git", "github", "bitbucket", "outlook-desktop", "graph", "transcripts"]
    assert READERS["outlook-desktop"] is outlook_com.collect_outlook_desktop
    assert CONFIGURED["outlook-desktop"] is outlook_com.configured
