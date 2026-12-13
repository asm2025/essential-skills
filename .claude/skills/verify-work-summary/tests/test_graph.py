import copy
import json
import subprocess
import sys
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from ws import graph_auth, graph_client
from ws.items import item_from_dict
from ws.period import resolve_period
from ws.sources import CONFIGURED, READERS, graph
from ws.sources.base import RunContext, TargetUnavailable
from ws.graph_client import GraphClient, GraphError
from ws.sources.graph import (
    graph_chat_message_to_item,
    graph_event_to_record,
    graph_message_to_record,
)
from ws.transcript_text import last_cue_end, srt_to_text, vtt_to_text

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "graph"
SCRIPTS = Path(__file__).resolve().parents[4] / "skills" / "work-summary" / "scripts"
TORONTO = ZoneInfo("America/Toronto")
NOW = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)
UPCOMING_END = datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc)
PERIOD = resolve_period(
    None, start=date(2026, 12, 7), end=date(2026, 12, 11), tz=TORONTO,
    work_week=["mon", "tue", "wed", "thu", "fri"], now=NOW,
)
JOIN = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0"
ME = "u-me"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def by_id(entries, wanted):
    return next(e for e in entries if e["id"] == wanted)


MESSAGES = load("messages.json")
EVENTS = load("events.json")["value"]
CHATS = load("chats.json")["value"]
CHAT_MESSAGES = load("chat_messages.json")["value"]
VTT = (FIXTURES / "transcript.vtt").read_text(encoding="utf-8")


# --- converters -----------------------------------------------------------------------------


def test_message_record():
    sent = graph_message_to_record(by_id(MESSAGES["sentitems"], "AAMk-sent-1"), "sent")
    assert sent.folder == "sent"
    assert sent.when == datetime(2026, 12, 8, 15, 4, 5, tzinfo=timezone.utc)
    assert sent.sender == "Alex.Morgan@Woodgrove.com"  # bare_address lowercases it when building the item
    assert sent.to == ["sara@woodgrove.com"] and sent.cc == ["dev@woodgrove.com"]
    assert sent.conversation_id == "conv-1"
    assert sent.importance == 1 and sent.flagged is False
    assert sent.link == "https://outlook.office365.com/owa/?ItemID=AAMk-sent-1"
    received = graph_message_to_record(by_id(MESSAGES["inbox"], "AAMk-in-2"), "received")
    assert received.folder == "received"
    assert received.when == datetime(2026, 12, 9, 13, 0, 3, tzinfo=timezone.utc)
    assert received.importance == 2 and received.flagged is True
    low = graph_message_to_record(by_id(MESSAGES["inbox"], "AAMk-in-3"), "received")
    assert low.importance == 0


def test_message_record_without_a_time_is_rejected():
    with pytest.raises(ValueError):
        graph_message_to_record(by_id(MESSAGES["sentitems"], "AAMk-draft-1"), "sent")


def test_message_record_tolerates_missing_parts():
    record = graph_message_to_record({"id": "m", "sentDateTime": "2026-12-08T15:04:05Z"}, "sent")
    assert (record.subject, record.sender, record.to, record.cc) == ("", "", [], [])
    assert record.conversation_id is None and record.link is None and record.flagged is False


@pytest.mark.parametrize("graph_response, expected", [
    ("accepted", "accepted"), ("organizer", "organizer"), ("tentativelyAccepted", "tentative"),
    ("declined", "declined"), ("none", "none"), ("notResponded", "none"),
])
def test_event_response_mapping(graph_response, expected):
    event = copy.deepcopy(EVENTS[0])
    event["responseStatus"]["response"] = graph_response
    assert graph_event_to_record(event).response == expected


def test_event_record():
    standup = graph_event_to_record(by_id(EVENTS, "EV-standup"))
    assert standup.start == datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)  # 7-digit fraction, no offset
    assert standup.end == datetime(2026, 12, 8, 14, 30, tzinfo=timezone.utc)
    assert standup.start.utcoffset() == timedelta(0)
    assert standup.join_url == JOIN
    assert standup.organizer == "sara@woodgrove.com" and standup.attendees == ["alex.morgan@woodgrove.com"]
    assert standup.response == "accepted" and standup.show_as == "busy"
    assert standup.all_day is False and standup.canceled is False
    assert standup.link.endswith("EV-standup")
    assert graph_event_to_record(by_id(EVENTS, "EV-declined")).response == "declined"
    assert graph_event_to_record(by_id(EVENTS, "EV-tentative")).response == "tentative"
    assert graph_event_to_record(by_id(EVENTS, "EV-notresponded")).response == "none"
    assert graph_event_to_record(by_id(EVENTS, "EV-free")).show_as == "free"
    assert graph_event_to_record(by_id(EVENTS, "EV-allday")).all_day is True
    assert graph_event_to_record(by_id(EVENTS, "EV-canceled")).canceled is True
    assert graph_event_to_record(by_id(EVENTS, "EV-declined")).join_url is None  # onlineMeeting is null


def test_event_show_as_mapping():
    event = copy.deepcopy(EVENTS[0])
    for graph_value, expected in (("workingElsewhere", "elsewhere"), ("oof", "oof"), ("unknown", "busy"), ("tentative", "tentative")):
        event["showAs"] = graph_value
        assert graph_event_to_record(event).show_as == expected


def test_event_time_zone_handling():
    event = copy.deepcopy(EVENTS[0])
    event["start"] = {"dateTime": "2026-12-08T09:00:00.0000000", "timeZone": "America/Toronto"}
    record = graph_event_to_record(event)
    assert record.start.astimezone(timezone.utc) == datetime(2026, 12, 8, 14, 0, tzinfo=timezone.utc)
    event["start"] = {"dateTime": "2026-12-08T09:00:00.0000000", "timeZone": "Eastern Standard Time"}
    with pytest.raises(ValueError, match="Eastern Standard Time"):
        graph_event_to_record(event)


def test_chat_only_mine():
    chat = CHATS[0]
    mine = graph_chat_message_to_item(by_id(CHAT_MESSAGES, "1733670000001"), chat, ME, "woodgrove", mailbox="alex")
    assert mine is not None
    assert mine.id == "graph:alex:chat:1733670000001"
    assert (mine.source, mine.kind, mine.client) == ("graph", "chat", "woodgrove")
    assert mine.start == "2026-12-08T18:00:00.123000+00:00"
    assert mine.thread == chat["id"]
    assert mine.title == "Teams chat with Sara Lee"
    assert mine.detail == "Deployed the hotfix for PMNV-33 now please check"  # html stripped, one line
    assert mine.refs == ["PMNV-33"]
    assert mine.people == ["alex.morgan@woodgrove.com", "sara@woodgrove.com"]
    item_from_dict(asdict(mine))  # a valid item (ruling R8: bare lowercase addresses)
    assert graph_chat_message_to_item(by_id(CHAT_MESSAGES, "1733670000002"), chat, ME, "woodgrove", "alex") is None
    assert graph_chat_message_to_item(by_id(CHAT_MESSAGES, "1733670000003"), chat, ME, "woodgrove", "alex") is None  # system event
    assert graph_chat_message_to_item(by_id(CHAT_MESSAGES, "1733670000004"), chat, ME, "woodgrove", "alex") is None  # deleted


def test_chat_item_label_for_a_group_chat():
    item = graph_chat_message_to_item(by_id(CHAT_MESSAGES, "1733670000001"), CHATS[1], ME, "woodgrove", "alex")
    assert item.title == "Teams Release crew"  # a group chat is named by its topic
    assert item.id == "graph:alex:chat:1733670000001"  # the id always carries the mailbox


# --- transcript text ------------------------------------------------------------------------


def test_vtt_to_text():
    text, speakers = vtt_to_text(VTT)
    assert speakers == ["Sara Lee", "Alex Morgan"]  # in order, deduplicated
    assert text.splitlines() == [
        "Sara Lee: Welcome everyone, let's start. First item is the build.",  # two cues, one speaker
        "Alex Morgan: The pipeline was failing & I fixed it.",
        "Sara Lee: Great.",
    ]
    assert "WEBVTT" not in text and "-->" not in text and "Generated by" not in text


def test_vtt_without_speaker_tags_and_with_markup():
    text, speakers = vtt_to_text("WEBVTT\n\n00:01.000 --> 00:03.000 align:start\n<c.yellow>Hello</c> <i>there</i>\nsecond line\n")
    assert (text, speakers) == ("Hello there second line", [])


def test_vtt_two_voices_in_one_cue():
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<v A>Hi</v><v B>Hello</v>\n"
    assert vtt_to_text(vtt) == ("A: Hi\nB: Hello", ["A", "B"])
    assert vtt_to_text("WEBVTT\n") == ("", [])


def test_srt_to_text():
    srt = (
        "1\n00:00:01,000 --> 00:00:03,000\nSara: Welcome all\n\n"
        "2\n00:00:03,500 --> 00:00:06,000\nAlex: Thanks\n\n"
        "3\n00:00:06,500 --> 00:00:09,000\nSara: First, the build\nNote: it is red\n"
    )
    text, speakers = srt_to_text(srt)
    assert speakers == ["Sara"]  # only a prefix that starts two cues counts as a speaker
    assert text.splitlines()[0] == "Sara: Welcome all"
    assert "Alex: Thanks" in text
    assert srt_to_text("1\n00:00:01,000 --> 00:00:02,000\n<v Zed>Plain</v>\n") == ("Zed: Plain", ["Zed"])


def test_last_cue_end():
    assert last_cue_end(VTT) == timedelta(minutes=1, seconds=5, milliseconds=125)
    assert last_cue_end("1\n01:02:03,500 --> 01:02:04,250\nx\n") == timedelta(hours=1, minutes=2, seconds=4, milliseconds=250)
    assert last_cue_end("WEBVTT\n\n00:01.000 --> 00:03.500\nx\n") == timedelta(seconds=3, milliseconds=500)
    assert last_cue_end("no cues here") is None


def test_pure_modules_do_not_import_msal():
    code = (
        f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
        "import ws.transcript_text, ws.graph_client, ws.graph_auth, ws.sources.graph, ws.sources; "
        "bad = [m for m in ('msal', 'msal_extensions', 'requests') if m in sys.modules]; "
        "sys.exit(1 if bad else 0)"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


# --- the HTTP client ------------------------------------------------------------------------


class Response:
    def __init__(self, body=None, status=200, text="", headers=None):
        self._body, self.status_code, self.text, self.headers = body, status, text, headers or {}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    """Serves `responses` in order and records every call."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": dict(headers or {}), "timeout": timeout})
        return self.responses.pop(0)


def test_paging():
    session = FakeSession(
        Response({"value": [{"id": 1}, {"id": 2}], "@odata.nextLink": f"{graph_client.BASE}/me/messages?$skiptoken=abc"}),
        Response({"value": [{"id": 3}]}),
    )
    client = GraphClient("tok", session)
    assert [e["id"] for e in client.pages("/me/messages", {"$top": 2})] == [1, 2, 3]
    assert [c["url"] for c in session.calls] == [f"{graph_client.BASE}/me/messages", f"{graph_client.BASE}/me/messages?$skiptoken=abc"]
    assert session.calls[0]["params"] == {"$top": 2} and session.calls[1]["params"] is None  # the link carries its query
    for call in session.calls:
        assert call["headers"]["Prefer"] == 'outlook.timezone="UTC", IdType="ImmutableId"'  # ids survive folder moves
        assert call["headers"]["Authorization"] == "Bearer tok"
        assert call["timeout"] == graph_client.TIMEOUT_SECONDS


def test_paging_never_follows_a_link_off_graph():
    session = FakeSession(Response({"value": [], "@odata.nextLink": "https://evil.example.com/steal"}))
    with pytest.raises(GraphError, match="outside Microsoft Graph"):
        list(GraphClient("tok", session).pages("/me/messages"))
    assert len(session.calls) == 1  # the token went nowhere else


def test_text_asks_for_anything():
    session = FakeSession(Response(text="WEBVTT"))
    assert GraphClient("tok", session).text("/me/x/content", {"$format": "text/vtt"}) == "WEBVTT"
    assert session.calls[0]["headers"]["Accept"] == "*/*"


@pytest.mark.parametrize("status, fragment", [
    (401, "rejected the sign-in"), (403, "denied access"), (404, "not found"), (500, "HTTP 500"),
])
def test_http_errors(status, fragment):
    session = FakeSession(Response({"error": {"code": "SomeCode", "message": "secret details"}}, status))
    with pytest.raises(GraphError, match=fragment) as info:
        GraphClient("tok-SECRET", session).get("/me")
    assert info.value.status == status
    assert "tok-SECRET" not in str(info.value)
    assert "SomeCode" in str(info.value)


def test_an_expired_token_is_refreshed_once_and_the_call_retried():
    asked = []

    def refresh():
        asked.append(1)
        return "tok-NEW"

    session = FakeSession(Response(None, 401), Response({"value": []}))
    client = GraphClient("tok-OLD", session, refresh=refresh)
    assert client.get("/me") == {"value": []}
    assert [c["headers"]["Authorization"] for c in session.calls] == ["Bearer tok-OLD", "Bearer tok-NEW"]
    session.responses.append(Response({"value": []}))
    client.get("/me")
    assert session.calls[-1]["headers"]["Authorization"] == "Bearer tok-NEW" and asked == [1]  # kept for later calls


def test_a_401_after_the_refresh_is_reported_and_not_retried_again():
    session = FakeSession(Response(None, 401), Response(None, 401))
    with pytest.raises(GraphError, match="rejected the sign-in") as info:
        GraphClient("tok-OLD", session, refresh=lambda: "tok-NEW").get("/me")
    assert info.value.status == 401 and len(session.calls) == 2


def test_a_failed_refresh_reports_the_original_401():
    def refresh():
        raise RuntimeError("tok-SECRET could not be refreshed")

    session = FakeSession(Response(None, 401))
    with pytest.raises(GraphError, match="rejected the sign-in") as info:
        GraphClient("tok-OLD", session, refresh=refresh).get("/me")
    assert "SECRET" not in str(info.value) and len(session.calls) == 1
    session = FakeSession(Response(None, 401))
    with pytest.raises(GraphError):
        GraphClient("tok-OLD", session, refresh=lambda: None).get("/me")  # nothing to refresh to
    assert len(session.calls) == 1


def test_a_client_without_a_refresh_does_not_retry_a_401():
    session = FakeSession(Response(None, 401))
    with pytest.raises(GraphError):
        GraphClient("tok", session).get("/me")
    assert len(session.calls) == 1


def test_signed_in_clients_can_refresh_their_token(monkeypatch):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: "tok-cache")
    client = graph.signed_in_client(MAILBOX, False)
    assert client._refresh is not None
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: "tok-cache-2")
    assert client._refresh() == "tok-cache-2"
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, allow_plaintext: "none")
    monkeypatch.setattr(graph_auth, "sign_in_for_session", lambda mailbox, **kw: "tok-session")
    session_client = graph.signed_in_client(MAILBOX, False, sign_in=True)
    monkeypatch.setattr(graph_auth, "session_token", lambda mailbox: "tok-session-2")
    assert session_client._refresh() == "tok-session-2"


def test_throttling_is_retried(monkeypatch):
    waits = []
    monkeypatch.setattr(graph_client.time, "sleep", waits.append)
    session = FakeSession(Response(None, 429, headers={"Retry-After": "3"}), Response(None, 503), Response({"value": [{"id": 1}]}))
    assert list(GraphClient("tok", session).pages("/me/chats")) == [{"id": 1}]
    assert waits == [3.0, 4.0]
    exhausted = FakeSession(*[Response(None, 429) for _ in range(graph_client.MAX_ATTEMPTS)])
    with pytest.raises(GraphError) as info:
        GraphClient("tok", exhausted).get("/me")
    assert info.value.status == 429


def test_network_failure_hides_the_cause(monkeypatch):
    class Broken:
        def get(self, *a, **k):
            raise ConnectionError("https://graph?token=SECRET")

    with pytest.raises(GraphError) as info:
        GraphClient("tok", Broken()).get("/me")
    assert "SECRET" not in str(info.value) and "ConnectionError" in str(info.value)


# --- a fake Graph for the reader --------------------------------------------------------------

# The series' transcripts: two inside the period, one from an earlier occurrence.
TRANSCRIPTS = [
    {"id": "TR-1", "createdDateTime": "2026-12-08T14:02:11.1234567Z"},
    {"id": "TR-2", "createdDateTime": "2026-12-09T14:01:00Z"},
    {"id": "TR-old", "createdDateTime": "2026-11-24T14:00:00Z"},
]
TREE = {  # folder id -> (display name, parent id)
    "inbox-id": ("Inbox", None), "sent-id": ("Sent Items", None), "archive-id": ("Archive", None),
    "clients-id": ("Clients", "inbox-id"), "woodgrove-id": ("Woodgrove", "clients-id"),
}
FOLDER_MESSAGES = {"sent-id": "sentitems", "inbox-id": "inbox", "woodgrove-id": "woodgrove"}


class FakeGraph:
    """Stands in for GraphClient: serves the fixtures by URL and records every call."""

    instances = []
    forbidden = {}  # url prefix -> HTTP status to fail with

    def __init__(self, token, refresh=None):
        self.token = token
        self.calls = []
        FakeGraph.instances.append(self)

    def _children(self, parent):
        return [
            {"id": fid, "displayName": name, "childFolderCount": sum(1 for _, (_, p) in TREE.items() if p == fid)}
            for fid, (name, p) in TREE.items() if p == parent
        ]

    def _check(self, url):
        for prefix, status in FakeGraph.forbidden.items():
            if url.startswith(prefix):
                raise GraphError(f"Graph denied access (HTTP {status}): consent may be missing", status)

    def get(self, url, params=None):
        self.calls.append((url, params))
        self._check(url)
        if url == "/me/mailFolders/inbox":
            return {"id": "inbox-id"}
        if url == "/me/mailFolders/sentitems":
            return {"id": "sent-id"}
        if url == "/me":
            return {"id": ME}
        raise AssertionError(f"unexpected get {url}")

    def text(self, url, params=None):
        self.calls.append((url, params))
        return VTT

    def pages(self, url, params=None):
        self.calls.append((url, params))
        self._check(url)
        if url == "/me/mailFolders":
            yield from self._children(None)
        elif url.endswith("/childFolders"):
            yield from self._children(url.split("/")[3])
        elif url.endswith("/messages") and url.startswith("/me/mailFolders/"):
            yield from MESSAGES[FOLDER_MESSAGES.get(url.split("/")[3], "none")] if url.split("/")[3] in FOLDER_MESSAGES else []
        elif url == "/me/calendarView":
            yield from EVENTS
        elif url == "/me/chats":
            yield from CHATS
        elif url.startswith("/me/chats/") and url.endswith("/messages"):
            yield from CHAT_MESSAGES if "chat-1" in url else []
        elif url == "/me/onlineMeetings":
            if params["$filter"] == f"JoinWebUrl eq '{JOIN}'":
                yield {"id": "MEETING-1"}
        elif url == "/me/onlineMeetings/MEETING-1/transcripts":
            yield from TRANSCRIPTS
        else:
            raise AssertionError(f"unexpected pages {url}")


MAILBOX = {
    "name": "alex", "address": "alex.morgan@woodgrove.com", "backend": "graph",
    "folders": ["Sent Items", "Inbox", "Inbox/*"], "client_id": None, "teams": False, "calendar": True,
    "transcripts": False,
}


def client_cfg(**overrides):
    return {"mailboxes": [{**MAILBOX, **overrides}]}


@pytest.fixture
def fake_graph(monkeypatch):
    FakeGraph.instances = []
    FakeGraph.forbidden = {}
    monkeypatch.setattr(graph, "GraphClient", FakeGraph)
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: "token")
    return FakeGraph


def ctx(deep=False, upcoming=True, sign_in=None):
    return RunContext(
        run_dir=Path("."), deep=deep, now=NOW,
        upcoming_end={"woodgrove": UPCOMING_END} if upcoming else None, sign_in=sign_in,
    )


def read(cfg_client, deep=False, upcoming=True, settings=None, sign_in=None):
    cfg = {"settings": settings or {}}
    return list(graph.collect_graph(cfg, "woodgrove", cfg_client, PERIOD, ctx(deep, upcoming, sign_in)))


# --- the reader -----------------------------------------------------------------------------


def test_registered_and_configured():
    assert READERS["graph"] is graph.collect_graph
    assert CONFIGURED["graph"](client_cfg()) is True
    assert CONFIGURED["graph"](client_cfg(backend="outlook-desktop")) is False
    assert CONFIGURED["graph"]({}) is False
    assert list(READERS).index("graph") == list(READERS).index("outlook-desktop") + 1  # ruling R1 order


NO_CACHE = "no token cache on this machine; collect with --sign-in, or set allow_plaintext_token_cache"


def test_not_signed_in_skips(monkeypatch):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, allow_plaintext: "encrypted")
    iterator = graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(), PERIOD, ctx())
    with pytest.raises(TargetUnavailable) as info:
        next(iterator)
    assert info.value.target == "alex"
    assert info.value.reason == "not signed in; run auth.py login alex"


def test_sign_in_check_failure_skips_instead_of_crashing(monkeypatch):
    def broken(mailbox, allow_plaintext):
        raise ValueError("Unable to get authority configuration")

    monkeypatch.setattr(graph_auth, "silent_token", broken)
    with pytest.raises(TargetUnavailable, match="sign-in check failed"):
        next(graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(), PERIOD, ctx()))


def test_plaintext_setting_reaches_the_sign_in(monkeypatch, fake_graph):
    seen = []
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, plain: seen.append(plain) or "token")
    read(client_cfg(), settings={"allow_plaintext_token_cache": True})
    assert seen == [True]


def test_reads_mail_and_calendar(fake_graph):
    ((target, items),) = read(client_cfg())
    assert target == "alex"
    by = {i.id: i for i in items}
    assert set(by) == {
        "graph:alex:AAMk-sent-1",  # sent mail
        "graph:alex:AAMk-in-1",  # received, in a conversation I wrote in
        "graph:alex:AAMk-in-2",  # received, high importance and flagged
        "graph:alex:AAMk-vig-1",  # from Inbox/Clients/Woodgrove, high importance
        "graph:alex:EV-standup", "graph:alex:EV-standup-2", "graph:alex:EV-mine",  # meetings that count
        "graph:alex:EV-next",  # upcoming
    }
    assert all(i.source == "graph" and i.client == "woodgrove" for i in items)
    assert by["graph:alex:AAMk-sent-1"].kind == "email_sent"
    assert by["graph:alex:AAMk-in-1"].kind == "email_received"
    assert by["graph:alex:AAMk-in-2"].flags == ["important", "flagged"]
    assert by["graph:alex:AAMk-sent-1"].people == ["alex.morgan@woodgrove.com", "sara@woodgrove.com", "dev@woodgrove.com"]
    assert by["graph:alex:EV-standup"].kind == "meeting"
    assert by["graph:alex:EV-standup"].start == "2026-12-08T14:00:00+00:00"
    assert by["graph:alex:EV-mine"].refs == ["PMNV-33"]
    assert by["graph:alex:EV-next"].flags == ["upcoming"]
    assert by["graph:alex:EV-standup"].flags == []
    for item in items:
        item_from_dict(asdict(item))  # every item is valid (ruling R8)


def test_every_folder_is_read_once_with_the_right_kind(fake_graph):
    read(client_cfg())
    calls = fake_graph.instances[0].calls
    read_folders = [u.split("/")[3] for u, _ in calls if u.startswith("/me/mailFolders/") and u.endswith("/messages")]
    assert sorted(read_folders) == ["clients-id", "inbox-id", "sent-id", "woodgrove-id"]  # Inbox/* recurses; inbox once
    sent_params = next(p for u, p in calls if u == "/me/mailFolders/sent-id/messages")
    assert sent_params["$filter"].startswith("sentDateTime ge 2026-12-07T05:00:00Z and sentDateTime lt 2026-12-12T05:00:00Z")
    inbox_params = next(p for u, p in calls if u == "/me/mailFolders/inbox-id/messages")
    assert inbox_params["$filter"].startswith("receivedDateTime ge ")


def test_calendar_is_read_for_the_period_and_the_upcoming_window(fake_graph):
    read(client_cfg())
    windows = [(p["startDateTime"], p["endDateTime"]) for u, p in fake_graph.instances[0].calls if u == "/me/calendarView"]
    assert windows == [("2026-12-07T05:00:00Z", "2026-12-12T05:00:00Z"), ("2026-12-11T15:00:00Z", "2026-12-18T05:00:00Z")]
    fake_graph.instances.clear()
    ((_, items),) = read(client_cfg(), upcoming=False)
    assert len([u for u, _ in fake_graph.instances[0].calls if u == "/me/calendarView"]) == 1
    assert not any("upcoming" in i.flags for i in items)
    fake_graph.instances.clear()
    ((_, items),) = read(client_cfg(calendar=False))
    assert not any(i.kind == "meeting" for i in items)
    assert not [u for u, _ in fake_graph.instances[0].calls if u == "/me/calendarView"]


def test_folder_by_display_name_and_missing_folder(fake_graph):
    ((_, items),) = read(client_cfg(folders=["Inbox/Clients/Woodgrove"], calendar=False))
    assert [i.id for i in items] == ["graph:alex:AAMk-vig-1"]
    with pytest.raises(TargetUnavailable) as info:
        read(client_cfg(folders=["Inbox", "Projects/Alpha"]))
    assert info.value.target == "alex" and "'Projects/Alpha' not found" in info.value.reason
    with pytest.raises(TargetUnavailable, match="'Inbox/Nope' not found"):
        read(client_cfg(folders=["Inbox/Nope"]))


def test_folder_names_match_without_case(fake_graph):
    ((_, items),) = read(client_cfg(folders=["inbox/clients/WOODGROVE"], calendar=False))
    assert [i.id for i in items] == ["graph:alex:AAMk-vig-1"]


def test_sent_kind_follows_the_folder_entry(fake_graph):
    ((_, items),) = read(client_cfg(folders=["Sent Items"], calendar=False))
    assert [(i.id, i.kind) for i in items] == [("graph:alex:AAMk-sent-1", "email_sent")]  # the draft is skipped


def test_consent_error_is_a_skipped_target_with_the_hint(fake_graph):
    fake_graph.forbidden = {"/me/calendarView": 403}
    with pytest.raises(TargetUnavailable) as info:
        read(client_cfg())
    assert "HTTP 403" in info.value.reason
    assert "see references/admin-consent-request.md" in info.value.reason
    assert "Calendars.Read" in info.value.reason


def test_targets_per_data_type(fake_graph):
    iterator = graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(teams=True, transcripts=True), PERIOD, ctx())
    names = [target for target, _ in iterator]
    assert names == ["alex", "alex teams", "alex transcripts"]
    names = [t for t, _ in graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(teams=False), PERIOD, ctx())]
    assert names == ["alex"]


def test_one_client_serves_all_targets_of_a_mailbox(fake_graph):
    list(graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(teams=True, transcripts=True), PERIOD, ctx()))
    assert len(fake_graph.instances) == 1
    calendar_calls = [u for u, _ in fake_graph.instances[0].calls if u == "/me/calendarView"]
    assert len(calendar_calls) == 2  # the period once (shared with transcripts) and the upcoming window


def test_teams_target_reads_only_my_messages_in_the_period(fake_graph):
    results = dict(read(client_cfg(teams=True)))
    items = results["alex teams"]
    assert [i.id for i in items] == ["graph:alex:chat:1733670000001"]
    assert items[0].kind == "chat" and items[0].thread == CHATS[0]["id"]
    chat_calls = [u for u, _ in fake_graph.instances[0].calls if u.startswith("/me/chats/")]
    assert chat_calls == [f"/me/chats/{CHATS[0]['id']}/messages"]  # the quiet group chat is not opened
    params = next(p for u, p in fake_graph.instances[0].calls if u.endswith("/messages") and u.startswith("/me/chats/"))
    # Graph filters a chat's messages by createdDateTime only with `lt`, so the start is enforced by paging
    assert params["$filter"] == "createdDateTime lt 2026-12-12T05:00:00Z"
    assert params["$orderby"] == "createdDateTime desc"


def test_teams_stops_at_the_first_message_before_the_period(fake_graph, monkeypatch):
    stray = {**by_id(CHAT_MESSAGES, "1733670000001"), "id": "stray", "createdDateTime": "2026-12-08T12:00:00Z"}
    ordered = [*CHAT_MESSAGES]  # newest first, ending with a message from 2026-12-01
    assert ordered[-1]["createdDateTime"] < "2026-12-07"
    monkeypatch.setattr(sys.modules[__name__], "CHAT_MESSAGES", [*ordered, stray])
    items = dict(read(client_cfg(teams=True)))["alex teams"]
    # newest first, so the first message older than the period ends the chat: nothing after it is read
    assert [i.id for i in items] == ["graph:alex:chat:1733670000001"]


def test_teams_consent_missing_does_not_hide_the_mail(fake_graph):
    fake_graph.forbidden = {"/me/chats": 403}
    cfg = {"settings": {}}
    iterator = graph.collect_graph(cfg, "woodgrove", client_cfg(teams=True), PERIOD, ctx())
    target, items = next(iterator)
    assert target == "alex" and items
    with pytest.raises(TargetUnavailable) as info:
        next(iterator)
    assert info.value.target == "alex teams" and "Chat.Read" in info.value.reason


def test_teams_finds_me_from_the_members_when_me_is_denied(fake_graph, monkeypatch):
    original = FakeGraph.get

    def get(self, url, params=None):
        if url == "/me":
            raise GraphError("Graph denied access (HTTP 403): consent may be missing", 403)
        return original(self, url, params)

    monkeypatch.setattr(FakeGraph, "get", get)
    items = dict(read(client_cfg(teams=True)))["alex teams"]
    assert [i.id for i in items] == ["graph:alex:chat:1733670000001"]


def test_transcripts_target(fake_graph):
    items = dict(read(client_cfg(transcripts=True)))["alex transcripts"]
    assert [i.id for i in items] == ["graph:alex:transcript:TR-1", "graph:alex:transcript:TR-2"]  # TR-old is outside the period
    first, second = items
    assert (first.kind, first.source, first.title) == ("transcript", "graph", "Daily standup")
    assert first.start == "2026-12-08T14:02:11.123456+00:00"  # dated from the transcript, not the first occurrence
    assert first.end == "2026-12-08T14:30:00+00:00"  # the matching occurrence's end
    assert second.start == "2026-12-09T14:01:00+00:00" and second.end == "2026-12-09T14:30:00+00:00"
    assert first.detail.startswith("Sara Lee: Welcome everyone")
    assert first.people == ["sara@woodgrove.com", "alex.morgan@woodgrove.com"]
    for item in items:
        item_from_dict(asdict(item))
    calls = fake_graph.instances[0].calls
    assert len([1 for u, _ in calls if u == "/me/onlineMeetings"]) == 1  # two occurrences, one lookup
    assert len([1 for u, _ in calls if u == "/me/onlineMeetings/MEETING-1/transcripts"]) == 1
    fetched = [(u, p) for u, p in calls if u.endswith("/content")]
    assert fetched == [
        ("/me/onlineMeetings/MEETING-1/transcripts/TR-1/content", {"$format": "text/vtt"}),
        ("/me/onlineMeetings/MEETING-1/transcripts/TR-2/content", {"$format": "text/vtt"}),
    ]


def test_transcript_lookup_uses_join_url(fake_graph):
    client = FakeGraph("t")
    events = [graph_event_to_record(e) for e in EVENTS]
    items = graph._transcript_items(client, events, "woodgrove", "alex", False, PERIOD)
    lookups = [p["$filter"] for u, p in client.calls if u == "/me/onlineMeetings"]
    assert lookups == [f"JoinWebUrl eq '{JOIN}'"]  # only events with a join URL, once per URL
    assert [i.id for i in items] == ["graph:alex:transcript:TR-1", "graph:alex:transcript:TR-2"]
    no_url = [graph_event_to_record(by_id(EVENTS, "EV-mine"))]
    client = FakeGraph("t")
    assert graph._transcript_items(client, no_url, "woodgrove", "alex", False, PERIOD) == []
    assert client.calls == []


def test_a_series_with_the_same_transcript_twice_gives_one_item(fake_graph, monkeypatch):
    monkeypatch.setattr(FakeGraph, "pages", _with_transcripts(FakeGraph.pages, TRANSCRIPTS[:2] + TRANSCRIPTS[:1]))
    events = [graph_event_to_record(e) for e in EVENTS]
    items = graph._transcript_items(FakeGraph("t"), events, "woodgrove", "alex", False, PERIOD)
    assert [i.id for i in items] == ["graph:alex:transcript:TR-1", "graph:alex:transcript:TR-2"]


def _with_transcripts(original, transcripts):
    def pages(self, url, params=None):
        if url == "/me/onlineMeetings/MEETING-1/transcripts":
            self.calls.append((url, params))
            return iter(transcripts)
        return original(self, url, params)

    return pages


def test_transcript_with_no_matching_event_ends_at_its_last_cue(fake_graph, monkeypatch):
    stray = {"id": "TR-3", "createdDateTime": "2026-12-10T09:00:00Z"}  # no occurrence near it
    monkeypatch.setattr(FakeGraph, "pages", _with_transcripts(FakeGraph.pages, [stray]))
    events = [graph_event_to_record(e) for e in EVENTS]
    (item,) = graph._transcript_items(FakeGraph("t"), events, "woodgrove", "alex", False, PERIOD)
    assert item.start == "2026-12-10T09:00:00+00:00"
    assert item.end == "2026-12-10T09:01:05.125000+00:00"  # the last cue of the transcript
    assert item.title == "Daily standup"  # the series' subject


def test_transcript_join_url_quotes_are_escaped(fake_graph):
    event = graph_event_to_record(by_id(EVENTS, "EV-standup"))
    event.join_url = "https://teams/join/o'brien"
    client = FakeGraph("t")
    graph._transcript_items(client, [event], "woodgrove", "alex", False, PERIOD)
    assert client.calls[0][1]["$filter"] == "JoinWebUrl eq 'https://teams/join/o''brien'"


def test_transcript_is_cut_unless_deep(monkeypatch, fake_graph):
    long_vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:09.000\n<v Sara>" + ("word " * 1000) + "</v>\n"
    monkeypatch.setattr(FakeGraph, "text", lambda self, url, params=None: long_vtt)
    short = dict(read(client_cfg(transcripts=True)))["alex transcripts"][0]
    assert len(short.detail) == graph.TRANSCRIPT_LIMIT == 2000
    assert short.detail.endswith("…")
    full = dict(read(client_cfg(transcripts=True), deep=True))["alex transcripts"][0]
    assert len(full.detail) > 2000 and full.detail.endswith("word")


def test_a_404_on_one_transcript_does_not_skip_the_rest_of_the_series(fake_graph, monkeypatch):
    def text(self, url, params=None):
        if "/TR-1/" in url:
            raise GraphError("not found on Graph (HTTP 404)", 404)
        return VTT

    monkeypatch.setattr(FakeGraph, "text", text)
    events = [graph_event_to_record(e) for e in EVENTS]
    items = graph._transcript_items(FakeGraph("t"), events, "woodgrove", "alex", False, PERIOD)
    assert [i.id for i in items] == ["graph:alex:transcript:TR-2"]


def test_chats_without_a_last_message_preview_are_still_read(fake_graph, monkeypatch):
    bare = [{k: v for k, v in chat.items() if k != "lastMessagePreview"} for chat in CHATS]
    original = FakeGraph.pages

    def pages(self, url, params=None):
        if url == "/me/chats":
            self.calls.append((url, params))
            return iter(bare)
        return original(self, url, params)

    monkeypatch.setattr(FakeGraph, "pages", pages)
    items = dict(read(client_cfg(teams=True)))["alex teams"]
    assert [i.id for i in items] == ["graph:alex:chat:1733670000001"]
    opened = [u for u, _ in fake_graph.instances[0].calls if u.startswith("/me/chats/")]
    assert len(opened) == 2  # with no preview a chat cannot be ruled out, so both are opened


def test_event_messages_in_sent_items_are_not_mail():
    base = by_id(MESSAGES["sentitems"], "AAMk-sent-1")
    page = [
        {**base, "id": "m-real", "subject": "Real mail"},
        {**base, "id": "m-typed", "subject": "Typed mail", "@odata.type": "#microsoft.graph.message"},
        {**base, "id": "m-resp", "subject": "Accepted: Standup",
         "@odata.type": "#microsoft.graph.eventMessageResponse"},
        {**base, "id": "m-share", "subject": "Calendar shared",
         "@odata.type": "#microsoft.graph.calendarSharingMessage"},
    ]

    class Client:
        def pages(self, url, params=None):
            return iter(page)

    records = graph._read_mail(Client(), "sent-id", "sent", PERIOD)
    assert [r.subject for r in records] == ["Real mail", "Typed mail"]


def test_teams_expands_the_last_message_preview(fake_graph):
    read(client_cfg(teams=True))
    params = next(p for u, p in fake_graph.instances[0].calls if u == "/me/chats")
    assert params["$expand"] == "members,lastMessagePreview"


def test_mail_i_sent_that_a_rule_filed_in_a_custom_folder_is_sent(fake_graph):
    from ws.mail import MailRecord

    filed = MailRecord(id="m1", folder="received", subject="Status of PMNV-1",
                       when=datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc), sender="Alex.Morgan@Woodgrove.com")
    theirs = MailRecord(id="m2", folder="received", subject="Lunch",
                        when=datetime(2026, 12, 8, 11, 0, tzinfo=timezone.utc), sender="sara@woodgrove.com")
    items = graph._mail_items([filed, theirs], "woodgrove", "alex", "alex.morgan@woodgrove.com")
    assert [(i.id, i.kind) for i in items] == [("graph:alex:m1", "email_sent")]


def test_a_meeting_without_a_transcript_is_not_an_error(fake_graph, monkeypatch):
    def missing(self, url, params=None):
        raise GraphError("not found on Graph (HTTP 404)", 404)

    monkeypatch.setattr(FakeGraph, "text", missing)
    assert dict(read(client_cfg(transcripts=True)))["alex transcripts"] == []


@pytest.mark.parametrize("where, error, fragment", [
    ("text", GraphError("Graph answered HTTP 500", 500), "HTTP 500"),
    ("text", GraphError("cannot reach Microsoft Graph (ConnectionError)", None), "cannot reach Microsoft Graph"),
    ("text", GraphError("Graph answered HTTP 429", 429), "HTTP 429"),
    ("text", GraphError("Graph answered HTTP 400", 400), "HTTP 400"),
    ("pages", GraphError("Graph answered HTTP 500", 500), "HTTP 500"),
])
def test_transcript_failures_skip_the_target_with_a_reason(fake_graph, monkeypatch, where, error, fragment):
    if where == "text":
        def failing(self, url, params=None):
            raise error
    else:
        original = FakeGraph.pages

        def failing(self, url, params=None):
            if url == "/me/onlineMeetings":
                raise error
            return original(self, url, params)

    monkeypatch.setattr(FakeGraph, where, failing)
    iterator = graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(transcripts=True), PERIOD, ctx())
    next(iterator)  # the mail target still reads
    with pytest.raises(TargetUnavailable) as info:
        next(iterator)
    assert info.value.target == "alex transcripts" and fragment in info.value.reason


def test_transcript_consent_missing(fake_graph):
    fake_graph.forbidden = {"/me/onlineMeetings": 403}
    iterator = graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(transcripts=True), PERIOD, ctx())
    next(iterator)
    with pytest.raises(TargetUnavailable) as info:
        next(iterator)
    assert info.value.target == "alex transcripts"
    assert "OnlineMeetingTranscript.Read.All" in info.value.reason


def test_folder_paths(fake_graph):
    paths = graph.folder_paths(FakeGraph("t"))
    assert paths == ["Inbox", "Inbox/Clients", "Inbox/Clients/Woodgrove", "Sent Items", "Archive"]


def test_signed_in_client(monkeypatch):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, plain: "abc")
    assert isinstance(graph.signed_in_client(MAILBOX, False), GraphClient)
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, plain: None)
    with pytest.raises(TargetUnavailable, match="not signed in; run auth.py login alex"):
        graph.signed_in_client(MAILBOX, False)


def test_no_token_cache_skips_with_the_sign_in_hint(monkeypatch):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, allow_plaintext: "none")
    monkeypatch.setattr(graph_auth, "sign_in_for_session", lambda *a, **k: pytest.fail("signed in unasked"))
    with pytest.raises(TargetUnavailable) as info:
        graph.signed_in_client(MAILBOX, False)
    assert info.value.reason == NO_CACHE
    with pytest.raises(TargetUnavailable) as info:
        next(graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(), PERIOD, ctx()))
    assert info.value.reason == NO_CACHE


def test_sign_in_flag_signs_in_once_for_the_whole_run(monkeypatch, fake_graph):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, allow_plaintext: "none")
    signed = []

    def sign_in(mailbox, **kw):
        signed.append(mailbox["name"])
        return "session-token"

    monkeypatch.setattr(graph_auth, "sign_in_for_session", sign_in)
    for flag in ("all", frozenset({"alex"})):
        signed.clear()
        fake_graph.instances = []
        states = read(client_cfg(teams=True, transcripts=True), sign_in=flag)
        assert len(states) == 3 and all(items is not None for _, items in states)
        assert signed == ["alex"]  # the mailbox's three targets share one sign-in
        assert {g.token for g in fake_graph.instances} == {"session-token"}


def test_sign_in_flag_names_other_mailboxes_only(monkeypatch):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, allow_plaintext: "none")
    monkeypatch.setattr(graph_auth, "sign_in_for_session", lambda *a, **k: pytest.fail("not asked for this one"))
    with pytest.raises(TargetUnavailable) as info:
        next(graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(), PERIOD, ctx(sign_in=frozenset({"other"}))))
    assert info.value.reason == NO_CACHE


def test_sign_in_flag_leaves_a_mailbox_with_a_token_cache_to_auth_login(monkeypatch):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, allow_plaintext: "encrypted")
    monkeypatch.setattr(graph_auth, "sign_in_for_session", lambda *a, **k: pytest.fail("a cache exists"))
    with pytest.raises(TargetUnavailable, match="not signed in; run auth.py login alex"):
        next(graph.collect_graph({"settings": {}}, "woodgrove", client_cfg(), PERIOD, ctx(sign_in="all")))


def test_a_failed_session_sign_in_skips_the_mailbox_with_the_reason(monkeypatch):
    monkeypatch.setattr(graph_auth, "silent_token", lambda mailbox, allow_plaintext: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, allow_plaintext: "none")

    def refuse(mailbox, **kw):
        raise graph_auth.GraphAuthError("admin consent required (see references/admin-consent-request.md)")

    monkeypatch.setattr(graph_auth, "sign_in_for_session", refuse)
    with pytest.raises(TargetUnavailable, match="sign-in failed: admin consent required"):
        graph.signed_in_client(MAILBOX, False, sign_in=True)


def test_probe_says_how_to_sign_in_when_there_is_no_token_cache(monkeypatch):
    monkeypatch.setattr(graph_auth, "is_signed_in", lambda mailbox, plain: False)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mailbox, plain: "none")
    monkeypatch.setattr(graph_auth, "silent_token", lambda *a: pytest.fail("probe requested a token"))
    (state,) = graph.probe({"settings": {}}, "woodgrove", client_cfg())
    assert (state.status, state.reason) == ("skipped", NO_CACHE)
