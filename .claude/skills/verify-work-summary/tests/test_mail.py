from datetime import datetime, timedelta, timezone

import pytest

from ws.items import item_from_dict
from ws.mail import (
    EventRecord,
    MailRecord,
    counts_as_meeting,
    event_to_item,
    events_to_items,
    mail_to_item,
    normalize_subject,
    select_mail,
)

T0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "subject",
    [
        "RE: RE: Fw: Build",
        "AW: Build",
        "WG:Build",
        "RE[2]: Build",
        "SV: VS: Build",
        "TR: RV: Build",
        "رد: Build",
        "إعادة توجيه: Build",
        "回复: Build",
        "转发：Build",
        "回复：转发：Build",
        "答复: Build",
        "回覆: Build",
        "轉寄: Build",
        "FWD : Build",
        "  build  ",
        "Re:   BUILD",
    ],
)
def test_normalize_subject(subject):
    assert normalize_subject(subject) == "build"


def test_normalize_subject_keeps_inner_text_and_handles_empty():
    assert normalize_subject("Build re: the release") == "build re: the release"
    assert normalize_subject("Re:") == ""
    assert normalize_subject(None) == ""
    assert normalize_subject("Build\t  now") == "build now"


def rec(id, folder, subject, minutes=0, conv=None, importance=1, flagged=False, **kw):
    return MailRecord(
        id=id, folder=folder, subject=subject, when=T0 + timedelta(minutes=minutes),
        sender=kw.get("sender", "alex@woodgrove.com"), to=kw.get("to", []), cc=kw.get("cc", []),
        conversation_id=conv, importance=importance, flagged=flagged, link=None,
    )


def test_select_mail():
    records = [
        rec("s1", "sent", "Build status", 0, conv="C1"),
        rec("s2", "sent", "Release plan", 5, conv="C2"),
        rec("r1", "received", "RE: Build status", 10, conv="C1"),
        rec("r2", "received", "FW: Release plan", 20, conv="C9"),
        rec("r3", "received", "Lunch", 30),
        rec("r4", "received", "Server down", 40, importance=2),
        rec("r5", "received", "Please review", 50, flagged=True),
    ]
    kept = {r.id: (kind, flags) for r, kind, flags in select_mail(records)}
    assert kept == {
        "s1": ("email_sent", []),
        "s2": ("email_sent", []),
        "r1": ("email_received", []),
        "r2": ("email_received", []),
        "r4": ("email_received", ["important"]),
        "r5": ("email_received", ["flagged"]),
    }


def test_mail_sent_by_the_owner_and_filed_by_a_rule_counts_as_sent():
    me = "Alex Morgan <ALEX@woodgrove.com>"
    records = [
        rec("filed", "received", "Status of PMNV-1", 0, sender="alex@woodgrove.com", conv="C1"),
        rec("theirs", "received", "RE: Status of PMNV-1", 10, sender="sara@woodgrove.com", conv="C1"),
        rec("lone", "received", "Lunch", 20, sender="sara@woodgrove.com"),
    ]
    assert select_mail(records) == []  # without the address: nothing is sent, so nothing relates
    kept = {r.id: (r.folder, kind) for r, kind, _ in select_mail(records, own_addresses=[me])}
    assert kept == {"filed": ("sent", "email_sent"), "theirs": ("received", "email_received")}


def test_the_received_copy_of_a_mail_to_self_is_not_a_second_sent_mail():
    records = [
        rec("sent-copy", "sent", "Note to self", 0, sender="alex@woodgrove.com"),
        rec("inbox-copy", "received", "Note to self", 1, sender="alex@woodgrove.com"),
    ]
    kept = select_mail(records, own_addresses=["alex@woodgrove.com"])
    assert [(r.id, kind) for r, kind, _ in kept] == [("sent-copy", "email_sent"), ("inbox-copy", "email_received")]


def test_select_mail_is_in_time_order():
    records = [rec("late", "sent", "B", 30), rec("early", "sent", "A", 0), rec("mid", "sent", "C", 10)]
    assert [r.id for r, _, _ in select_mail(records)] == ["early", "mid", "late"]


def test_empty_subject_does_not_match():
    records = [rec("s", "sent", "", 0), rec("r", "received", "", 10), rec("r2", "received", "Re:", 20)]
    assert [r.id for r, _, _ in select_mail(records)] == ["s"]


def test_conversation_id_does_not_match_when_empty():
    records = [rec("s", "sent", "One", 0, conv=None), rec("r", "received", "Two", 10, conv=None)]
    assert [r.id for r, _, _ in select_mail(records)] == ["s"]


def test_related_received_keeps_its_flags():
    records = [
        rec("s", "sent", "Build", 0, conv="C"),
        rec("r", "received", "Re: Build", 10, conv="C", importance=2, flagged=True),
    ]
    assert select_mail(records)[1][2] == ["important", "flagged"]


def ev(**kw):
    base = dict(
        id="e1", subject="Standup", start=T0, end=T0 + timedelta(minutes=30),
        organizer="boss@woodgrove.com", attendees=["alex@woodgrove.com"], response="accepted",
        show_as="busy", all_day=False, canceled=False, link=None,
    )
    base.update(kw)
    return EventRecord(**base)


@pytest.mark.parametrize(
    "changes",
    [
        {"response": "declined"},
        {"response": "tentative"},
        {"response": "none"},
        {"show_as": "free"},
        {"all_day": True},
        {"canceled": True},
    ],
)
def test_counts_as_meeting_false(changes):
    assert counts_as_meeting(ev(**changes)) is False


@pytest.mark.parametrize("changes", [{}, {"response": "organizer"}, {"show_as": "oof"}, {"show_as": "tentative"}])
def test_counts_as_meeting_true(changes):
    assert counts_as_meeting(ev(**changes)) is True


def test_people_bare():
    record = rec(
        "m1", "sent", "Build", 0, conv="C1",
        sender='"Alex Morgan" <Alex.Morgan@Woodgrove.com>',
        to=["Boss@Woodgrove.com", '"Dup" <boss@woodgrove.com>', "not an address", ""],
        cc=["MAILTO:cc@fabrikam.com"],
    )
    item = mail_to_item(record, "email_sent", [], "woodgrove", "woodgrove-work")
    assert item.people == ["alex.morgan@woodgrove.com", "boss@woodgrove.com", "cc@fabrikam.com"]
    item_from_dict(item.__dict__)  # passes the schema (R8)


def test_mail_to_item_fields():
    record = rec("E1", "received", "AW: PMNV-33 build", 15, conv="CONV", importance=2,
                 sender="Boss@Woodgrove.com", to=["alex@woodgrove.com"])
    item = mail_to_item(record, "email_received", ["important"], "woodgrove", "woodgrove-work")
    assert item.id == "outlook:woodgrove-work:E1"
    assert (item.source, item.kind, item.client, item.project) == ("outlook-desktop", "email_received", "woodgrove", None)
    assert item.start == record.when.isoformat() and item.end is None
    assert item.refs == ["PMNV-33"] and item.flags == ["important"]
    assert item.thread == "CONV"
    assert item.detail == "from: boss@woodgrove.com"
    assert mail_to_item(record, "email_received", [], "woodgrove", "m", source="graph").source == "graph"


def test_thread_falls_back_to_normalized_subject():
    record = rec("E1", "sent", "Re: Fw: Build", 0, conv=None, to=["a@b.com"])
    item = mail_to_item(record, "email_sent", [], None, "m")
    assert item.thread == "build"
    assert item.detail == "to: a@b.com"
    assert mail_to_item(rec("E2", "sent", "", 0), "email_sent", [], None, "m").thread is None


def test_event_to_item():
    event = ev(organizer="Boss@Woodgrove.com", attendees=["ALEX@woodgrove.com", "x@y.com", "boss@woodgrove.com", "junk"])
    item = event_to_item(event, "woodgrove", "woodgrove-work", upcoming=False)
    assert item.id == "outlook:woodgrove-work:e1" and item.kind == "meeting"
    assert (item.start, item.end) == (event.start.isoformat(), event.end.isoformat())
    assert item.people == ["boss@woodgrove.com", "alex@woodgrove.com", "x@y.com"]
    assert item.flags == [] and item.project is None
    up = event_to_item(event, "woodgrove", "woodgrove-work", upcoming=True)
    assert up.flags == ["upcoming"]
    item_from_dict(up.__dict__)


def test_event_to_item_refuses_non_meetings_and_events_to_items_filters():
    declined = ev(id="d", response="declined")
    with pytest.raises(ValueError):
        event_to_item(declined, "woodgrove", "m", False)
    items = events_to_items([ev(id="a"), declined, ev(id="f", show_as="free")], "woodgrove", "m", True)
    assert [i.id for i in items] == ["outlook:m:a"] and items[0].flags == ["upcoming"]


def test_id_prefix_names_the_backend_in_the_id():
    record = rec("E1", "sent", "Build", 0, to=["a@b.com"])
    assert mail_to_item(record, "email_sent", [], None, "m").id == "outlook:m:E1"  # the default is unchanged
    assert mail_to_item(record, "email_sent", [], None, "m", source="graph", id_prefix="graph").id == "graph:m:E1"
    assert event_to_item(ev(id="e1"), None, "m", False).id == "outlook:m:e1"
    assert event_to_item(ev(id="e1"), None, "m", False, "graph", "graph").id == "graph:m:e1"
    assert [i.id for i in events_to_items([ev(id="e1")], None, "m", False, "graph", "graph")] == ["graph:m:e1"]
    assert [i.id for i in events_to_items([ev(id="e1")], None, "m", False)] == ["outlook:m:e1"]
