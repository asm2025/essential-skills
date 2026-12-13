import json

import pytest

from assign import read_run_items
from ws.assign import (
    LEVEL_EXCLUDED, apply_default_client, assign_clients, client_by_domains, count_dropped, levels_for, merge_meetings, rule_matches,
    select_items,
)
from ws.cli import UsageError
from ws.items import Item, read_items, write_items

OWN_FABRIKAM = "alex@fabrikam.com"
OWN_WOODGROVE = "alex@woodgrove.com"


def make_cfg(rules=(), default_client=None, audiences=None):
    return {
        "version": 1,
        "settings": {"default_client": default_client},
        "clients": {
            "fabrikam": {
                "domains": ["fabrikam.com"], "author_emails": [OWN_FABRIKAM],
                "mailboxes": [{"name": "fl", "address": "Alex@Fabrikam.com", "backend": "graph"}],
                "repos": [{"name": "portal", "path": "D:\\Work\\Fabrikam\\portal"}],
            },
            "woodgrove": {
                "domains": ["Woodgrove.com"], "author_emails": [OWN_WOODGROVE], "mailboxes": [],
                "repos": [{"name": "api", "path": "D:/Work/Woodgrove/api"}],
            },
        },
        "audiences": audiences if audiences is not None else {},
        "rules": list(rules),
    }


def mk(id, kind="meeting", start="2026-12-07T10:00:00+00:00", end="2026-12-07T11:00:00+00:00", **kw):
    kw.setdefault("source", "graph")
    kw.setdefault("title", id)
    return Item(id=id, kind=kind, start=start, end=end, **kw)


def rule(name, client, **match):
    return {"name": name, "client": client, "match": match}


# --------------------------------------------------------------------------- assignment

def test_rule_before_domain():
    cfg = make_cfg(rules=[rule("sync", "woodgrove", meeting_title="HeyWoodgrove sync")])
    item = mk("m1", title="heywoodgrove SYNC weekly", people=["bob@fabrikam.com"])
    assert assign_clients([item], cfg)[0].client == "woodgrove"


def test_domain_case_and_display_name():
    from ws.items import item_from_dict

    item = item_from_dict({
        "id": "m1", "source": "graph", "kind": "meeting", "start": "2026-12-07T10:00:00+00:00",
        "end": None, "title": "x", "people": ['"Bob" <Bob@Fabrikam.COM>'],
    })
    assert assign_clients([item], make_cfg())[0].client == "fabrikam"


def test_subdomain_does_not_match():
    item = mk("m1", people=["bob@mail.fabrikam.com"])
    assert assign_clients([item], make_cfg())[0].client is None


def test_own_addresses_ignored():
    # The owner's fabrikam address and mailbox address are present, but only woodgrove.com counts.
    item = mk("m1", people=[OWN_FABRIKAM, "alex@fabrikam.com", "carol@woodgrove.com"])
    out = assign_clients([item], make_cfg())[0]
    assert out.client == "woodgrove"
    assert "multi_client" not in out.flags


def test_own_mailbox_address_ignored_case_insensitively():
    item = mk("m1", people=["alex@fabrikam.com", "carol@woodgrove.com"])
    assert client_by_domains(item, make_cfg()["clients"]) == ("woodgrove", False)


def test_multi_client():
    item = mk("m1", people=["bob@fabrikam.com", "carol@woodgrove.com"])
    out = assign_clients([item], make_cfg(default_client="fabrikam"))[0]
    assert out.client is None
    assert "multi_client" in out.flags


def test_default_client():
    cfg = make_cfg(default_client="woodgrove")
    item = mk("m1", people=["x@gmail.com"])
    assigned = assign_clients([item], cfg)
    assert assigned[0].client is None  # assign_clients no longer applies the default
    out = apply_default_client(assigned, cfg)
    assert out[0].client == "woodgrove" and assigned[0].client is None  # the input is not changed
    assert apply_default_client(assign_clients([mk("m2")], make_cfg()), make_cfg())[0].client is None


def test_default_client_does_not_take_another_clients_recording():
    cfg = make_cfg(default_client="woodgrove")
    calendar = mk("cal", source="outlook-desktop", title="Flair roadmap", people=["bob@fabrikam.com"])
    fathom = mk("fathom:1", source="fathom", title="Flair roadmap",
                start="2026-12-07T10:01:00+00:00", end="2026-12-07T10:59:00+00:00",
                people=[], detail="Fabrikam confidential summary")
    items = merge_meetings(apply_default_client(merge_meetings(assign_clients([calendar, fathom], cfg), cfg), cfg), cfg)
    assert len(items) == 1
    assert items[0].client == "fabrikam"
    assert items[0].detail.startswith("Fabrikam confidential summary")
    assert all(i.client != "woodgrove" for i in items)


def test_recording_with_an_outside_address_merges_into_its_real_client_with_a_default_client():
    cfg = make_cfg(default_client="woodgrove")
    calendar = mk("cal", source="outlook-desktop", title="Flair roadmap", people=["bob@fabrikam.com"])
    fathom = mk("fathom:1", source="fathom", title="Flair roadmap",
                start="2026-12-07T10:01:00+00:00", end="2026-12-07T10:59:00+00:00",
                people=["x@gmail.com"], detail="Fabrikam confidential summary")
    items = merge_meetings(apply_default_client(merge_meetings(assign_clients([calendar, fathom], cfg), cfg), cfg), cfg)
    assert len(items) == 1
    assert items[0].client == "fabrikam"
    assert items[0].detail.startswith("Fabrikam confidential summary")
    assert all(i.client != "woodgrove" for i in items)


def test_default_client_gets_unmatched_items_and_they_merge():
    cfg = make_cfg(default_client="woodgrove")
    a = mk("fathom:2", source="fathom", title="Vendor call", people=["x@gmail.com"])
    b = mk("transcripts:x", kind="transcript", source="transcripts", title="Vendor call", people=[])
    items = merge_meetings(apply_default_client(merge_meetings(assign_clients([a, b], cfg), cfg), cfg), cfg)
    assert [i.client for i in items] == ["woodgrove"]


def test_default_client_never_takes_a_multi_client_item():
    cfg = make_cfg(default_client="woodgrove")
    item = mk("m1", people=["bob@fabrikam.com", "eve@woodgrove.com"])
    out = apply_default_client(assign_clients([item], cfg), cfg)[0]
    assert out.client is None and "multi_client" in out.flags


def test_recording_of_a_multi_client_meeting_never_goes_to_the_default_client():
    cfg = make_cfg(default_client="woodgrove")
    calendar = mk("cal", source="outlook-desktop", title="Joint review",
                  people=["bob@fabrikam.com", "eve@woodgrove.com"])
    fathom = mk("fathom:3", source="fathom", title="Joint review", people=[], detail="Fabrikam confidential summary")
    items = merge_meetings(apply_default_client(merge_meetings(assign_clients([calendar, fathom], cfg), cfg), cfg), cfg)
    assert all(i.client is None and "multi_client" in i.flags for i in items)
    assert all(i.client != "woodgrove" for i in items)


def test_reader_client_kept():
    commit = mk("c1", kind="commit", source="git", title="fix fabrikam.com bug", client="woodgrove",
                people=["bob@fabrikam.com"])
    assert assign_clients([commit], make_cfg())[0].client == "woodgrove"


def test_calendar_multi_client_flag():
    item = mk("m1", client="woodgrove", people=["carol@woodgrove.com", "bob@fabrikam.com"])
    out = assign_clients([item], make_cfg())[0]
    assert out.client == "woodgrove"
    assert "multi_client" in out.flags


def test_rule_first_match_wins_and_input_not_mutated():
    cfg = make_cfg(rules=[rule("a", "fabrikam", meeting_title="sync"), rule("b", "woodgrove", meeting_title="sync")])
    item = mk("m1", title="Sync")
    assert assign_clients([item], cfg)[0].client == "fabrikam"
    assert item.client is None


def test_rule_matches_keys():
    mail = mk("e1", kind="email_received", title="Invoice 42 for Woodgrove", people=["Bob@Fabrikam.com"])
    assert rule_matches(rule("r", "woodgrove", email_subject="invoice 42"), mail)
    assert not rule_matches(rule("r", "woodgrove", meeting_title="invoice"), mail)
    assert rule_matches(rule("r", "woodgrove", attendee="BOB@fabrikam.com"), mail)
    assert rule_matches(rule("r", "woodgrove", attendee="@Fabrikam.com"), mail)
    assert not rule_matches(rule("r", "woodgrove", attendee="@stech.com"), mail)
    # every key must hold
    assert not rule_matches(rule("r", "woodgrove", email_subject="invoice", attendee="x@y.com"), mail)
    meeting = mk("m1", title="Weekly Sync")
    assert rule_matches(rule("r", "woodgrove", meeting_title="weekly"), meeting)
    assert not rule_matches(rule("r", "woodgrove", email_subject="weekly"), meeting)


def test_rule_repo_path():
    item = mk("c1", kind="commit", source="git", project="portal")
    paths = {"portal": "D:\\Work\\Fabrikam\\portal", "api": "D:/Work/Woodgrove/api"}
    assert rule_matches(rule("r", "fabrikam", repo_path="d:/work/fabrikam/*"), item, paths)
    assert not rule_matches(rule("r", "fabrikam", repo_path="D:/Work/Woodgrove/*"), item, paths)
    # no repo found, or no project, means no match
    assert not rule_matches(rule("r", "fabrikam", repo_path="*"), mk("c2", project="unknown"), paths)
    assert not rule_matches(rule("r", "fabrikam", repo_path="*"), mk("c3"), paths)
    assert not rule_matches(rule("r", "fabrikam", repo_path="*"), item)


def test_rule_repo_path_through_assign_clients():
    cfg = make_cfg(rules=[rule("vig repos", "woodgrove", repo_path="D:/Work/Woodgrove/*")])
    item = mk("c1", kind="commit", source="agent", project="api")
    assert assign_clients([item], cfg)[0].client == "woodgrove"


def test_repo_name_shared_by_two_clients_needs_all_paths_to_match():
    cfg = make_cfg(rules=[rule("r", "woodgrove", repo_path="D:/Work/Woodgrove/*")])
    cfg["clients"]["fabrikam"]["repos"].append({"name": "api", "path": "D:/Work/Fabrikam/api"})
    assert assign_clients([mk("c1", kind="commit", project="api")], cfg)[0].client is None


# --------------------------------------------------------------------------- merging

def cal(id, client="woodgrove", **kw):
    return mk(id, source="graph", client=client, **kw)


def test_merge_calendar_and_notetaker():
    calendar = cal("cal1", title="Sprint Review", link="https://teams/1", people=["carol@woodgrove.com"])
    fathom = mk("f1", source="fathom", title="sprint review!", start="2026-12-07T10:02:00+00:00",
                end="2026-12-07T10:58:00+00:00", client="woodgrove", detail="Summary text",
                link="https://fathom/1", people=["dan@woodgrove.com"])
    out = merge_meetings([calendar, fathom], make_cfg())
    assert len(out) == 1
    merged = out[0]
    assert (merged.id, merged.start, merged.end) == ("cal1", calendar.start, calendar.end)
    assert merged.detail.startswith("Summary text")
    assert "https://fathom/1" in merged.detail
    assert merged.link == "https://teams/1"
    assert merged.sources == ["graph:cal1", "fathom:f1"]
    assert merged.people == ["carol@woodgrove.com", "dan@woodgrove.com"]


def test_merge_prefers_notetaker_detail_over_calendar_body():
    calendar = cal("cal1", title="Sprint", detail="Agenda body")
    fathom = mk("f1", source="fathom", title="sprint", client="woodgrove", detail="Notetaker summary")
    assert merge_meetings([fathom, calendar], make_cfg())[0].detail == "Notetaker summary"


def test_merge_by_shared_attendee_not_title():
    a = cal("a", title="Planning", people=["carol@woodgrove.com"])
    b = mk("b", source="fathom", title="Recording 7", client="woodgrove", people=["carol@woodgrove.com"])
    assert len(merge_meetings([a, b], make_cfg())) == 1


def test_owner_address_is_not_a_shared_attendee():
    a = cal("a", title="Planning", people=[OWN_WOODGROVE, "carol@woodgrove.com"])
    b = cal("b", title="Retro", people=[OWN_WOODGROVE, "dan@woodgrove.com"])
    assert len(merge_meetings([a, b], make_cfg())) == 2


def test_no_merge_small_overlap():
    a = cal("a", title="Alpha", people=["carol@woodgrove.com"], start="2026-12-07T10:00:00+00:00",
            end="2026-12-07T11:00:00+00:00")
    b = cal("b", title="Beta", people=["dan@woodgrove.com"], start="2026-12-07T10:50:00+00:00",
            end="2026-12-07T11:50:00+00:00")
    assert len(merge_meetings([a, b], make_cfg())) == 2


def test_half_of_the_shorter_one_merges():
    a = cal("a", title="Same", end="2026-12-07T12:00:00+00:00")  # 2h
    b = mk("b", source="fathom", title="Same", client="woodgrove", start="2026-12-07T10:30:00+00:00",
           end="2026-12-07T11:30:00+00:00")  # 1h, fully inside
    assert len(merge_meetings([a, b], make_cfg())) == 1


def test_overlap_math_uses_utc_across_dst():
    # 2026-11-01 Toronto falls back. The wall clocks 00:30-01:30 and 01:00-02:00 overlap, but in UTC
    # the meetings are 04:30-05:30 and 06:00-07:00, so they are disjoint.
    a = cal("a", title="Same", start="2026-11-01T00:30:00-04:00", end="2026-11-01T01:30:00-04:00")
    b = cal("b", title="Same", start="2026-11-01T01:00:00-05:00", end="2026-11-01T02:00:00-05:00")
    assert len(merge_meetings([a, b], make_cfg())) == 2
    c = cal("c", title="Same", start="2026-11-01T00:45:00-04:00", end="2026-11-01T01:15:00-04:00")
    assert len(merge_meetings([a, c], make_cfg())) == 1


def test_upcoming_not_merged():
    a = cal("a", title="Same", flags=["upcoming"])
    b = cal("b", title="Same")
    assert len(merge_meetings([a, b], make_cfg())) == 2
    assert len(merge_meetings([a, mk("c", source="fathom", title="Same", flags=["upcoming"])], make_cfg())) == 2


def test_different_clients_never_merge_with_each_other():
    a = cal("a", client="woodgrove", title="Same", people=["x@y.com"])
    b = cal("b", client="fabrikam", title="Same", people=["x@y.com"])
    out = merge_meetings([a, b], make_cfg())
    assert [(i.id, i.client) for i in out] == [("a", "woodgrove"), ("b", "fabrikam")]


def test_item_without_end_is_not_merged():
    a = cal("a", title="Same")
    b = cal("b", title="Same", end=None)
    assert len(merge_meetings([a, b], make_cfg())) == 2


def test_non_meeting_items_pass_through_in_order():
    commit = mk("c1", kind="commit", source="git", client="woodgrove")
    a, b = cal("a", title="Same"), mk("b", source="fathom", title="Same", client="woodgrove")
    out = merge_meetings([commit, a, b], make_cfg())
    assert [i.id for i in out] == ["c1", "a"]


def test_unassigned_merges_into_one_client():
    calendar = cal("cal1", client="woodgrove", title="Design sync", people=["carol@woodgrove.com"])
    other = cal("cal2", client="fabrikam", title="Other thing", start="2026-12-08T10:00:00+00:00",
                end="2026-12-08T11:00:00+00:00")
    fathom = mk("f1", source="fathom", title="Design sync", detail="Fathom summary", flags=["multi_client"],
                people=["carol@woodgrove.com", "bob@fabrikam.com"])
    out = merge_meetings([calendar, other, fathom], make_cfg())
    assert [i.id for i in out] == ["cal1", "cal2"]
    merged = out[0]
    assert merged.client == "woodgrove"
    assert merged.detail.startswith("Fathom summary")
    assert merged.sources == ["graph:cal1", "fathom:f1"]


@pytest.mark.parametrize("reverse", [False, True])
def test_unassigned_merge_is_order_independent(reverse):
    m = cal("m", client="woodgrove", title="Sync", people=["carol@woodgrove.com"])
    a = mk("a", source="fathom", title="Sync", people=["dan@woodgrove.com"], detail="A")
    # b matches m only through dan, who is a's attendee and not m's
    b = mk("b", source="fathom", title="Other", people=["dan@woodgrove.com"], detail="B")
    loose = [b, a] if reverse else [a, b]
    out = merge_meetings([m, *loose], make_cfg())
    by_id = {i.id: i for i in out}
    assert set(by_id) == {"m", "b"}
    assert by_id["b"].client is None and by_id["b"].flags == []
    assert by_id["m"].sources == ["graph:m", "fathom:a"]


def test_two_loose_items_both_merge_into_the_same_meeting():
    m = cal("m", client="woodgrove", title="Sync")
    a = mk("a", source="fathom", title="Sync", detail="A")
    b = mk("b", source="transcripts", kind="transcript", title="sync", detail="B")
    out = merge_meetings([m, a, b], make_cfg())
    assert [i.id for i in out] == ["m"]
    assert out[0].sources == ["graph:m", "fathom:a", "transcripts:b"]


def test_detail_preference_order():
    calendar = cal("m", title="Sync", detail="Calendar body")
    graph_transcript = mk("t", kind="transcript", source="graph", client="woodgrove", title="Sync",
                          detail="Teams transcript")
    assert merge_meetings([calendar, graph_transcript], make_cfg())[0].detail == "Teams transcript"
    fathom = mk("f", source="fathom", client="woodgrove", title="Sync", detail="Notetaker")
    assert merge_meetings([calendar, graph_transcript, fathom], make_cfg())[0].detail == "Notetaker"
    empty_fathom = mk("f", source="fathom", client="woodgrove", title="Sync", detail="  ")
    assert merge_meetings([calendar, graph_transcript, empty_fathom], make_cfg())[0].detail == "Teams transcript"


def test_merge_meetings_requires_cfg():
    with pytest.raises(TypeError):
        merge_meetings([])


def test_unassigned_two_client_match_stays():
    v = cal("v", client="woodgrove", title="Joint call", people=["carol@woodgrove.com"])
    f = cal("f", client="fabrikam", title="Joint call", people=["bob@fabrikam.com"])
    fathom = mk("f1", source="fathom", title="Joint call", detail="Summary", flags=["multi_client"],
                people=["carol@woodgrove.com", "bob@fabrikam.com"])
    out = merge_meetings([v, f, fathom], make_cfg())
    assert [(i.id, i.client) for i in out] == [("v", "woodgrove"), ("f", "fabrikam"), ("f1", None)]
    assert "multi_client" in out[2].flags
    assert out[0] == v and out[1] == f


def test_unassigned_two_client_match_gets_flag_even_without_attendees():
    v = cal("v", client="woodgrove", title="Joint call")
    f = cal("f", client="fabrikam", title="Joint call")
    fathom = mk("f1", source="fathom", title="Joint call")
    out = merge_meetings([v, f, fathom], make_cfg())
    assert out[2].client is None and "multi_client" in out[2].flags


def test_unassigned_no_match_stays_unflagged():
    out = merge_meetings([mk("f1", source="fathom", title="Lonely")], make_cfg())
    assert out[0].client is None and out[0].flags == []


def cross_cfg():
    cfg = make_cfg()
    cfg["clients"]["woodgrove"]["jira"] = [{"site": "woodgrove.atlassian.net", "projects": ["WGB"]}]
    cfg["clients"]["fabrikam"]["jira"] = [{"site": "fabrikam.atlassian.net", "projects": ["FT"]}]
    return cfg


def test_cross_client_merge_keeps_no_foreign_ref_or_address():
    from ws.hours import task_key_for

    cfg = cross_cfg()
    calendar = cal("cal1", client="woodgrove", title="Sync", people=["bob@woodgrove.com"], refs=["WGB-1"])
    fathom = mk("f1", source="fathom", title="Sync", detail="Roadmap summary",
                people=["bob@woodgrove.com", "carol@fabrikam.com", "alex@fabrikam.com", "ext@example.com"],
                refs=["FT-77", "WGB-9", "WGB-1", "OTHER-3"], project="fabrikam-portal")
    assigned = assign_clients([calendar, fathom], cfg)
    assert assigned[1].client is None and "multi_client" in assigned[1].flags
    (merged,) = merge_meetings(assigned, cfg)
    assert merged.client == "woodgrove" and "multi_client" in merged.flags
    assert merged.detail.startswith("Roadmap summary")  # the notetaker summary stays
    assert merged.refs == ["WGB-1", "WGB-9"]  # the base ref, then one matching the client's Jira projects
    assert merged.people == ["bob@woodgrove.com", "ext@example.com"]
    assert merged.project is None
    assert task_key_for(merged) == "WGB-1"
    # nothing of the other client reaches the files written for the woodgrove selection
    report, hours, _ = select_items([merged], {"woodgrove": "full"}, False)
    text = json.dumps([i.__dict__ for i in report + hours])
    for foreign in ("FT-77", "fabrikam", "OTHER-3", "carol"):
        assert foreign not in text


def test_cross_client_merge_without_base_refs_uses_the_clients_own_keys():
    from ws.hours import task_key_for

    cfg = cross_cfg()
    calendar = cal("cal1", client="woodgrove", title="Sync", people=["bob@woodgrove.com"])
    fathom = mk("f1", source="fathom", title="Sync", people=["bob@woodgrove.com", "carol@fabrikam.com"],
                refs=["FT-77"])
    (merged,) = merge_meetings(assign_clients([calendar, fathom], cfg), cfg)
    assert merged.refs == [] and task_key_for(merged) == "meeting:sync"


def test_merge_within_one_client_keeps_every_ref_and_person():
    cfg = cross_cfg()
    calendar = cal("cal1", client="woodgrove", title="Sync", people=["bob@woodgrove.com"])
    fathom = mk("f1", source="fathom", client="woodgrove", title="Sync", people=["dan@woodgrove.com"], refs=["WGB-5"])
    (merged,) = merge_meetings([calendar, fathom], cfg)
    assert merged.refs == ["WGB-5"] and merged.people == ["bob@woodgrove.com", "dan@woodgrove.com"]


# --------------------------------------------------------------------------- selection

def sample_items():
    return [
        mk("fc", kind="commit", source="git", client="fabrikam"),
        mk("fe", kind="email_sent", client="fabrikam"),
        mk("vc", kind="commit", source="git", client="woodgrove"),
        mk("ve", kind="email_sent", client="woodgrove"),
        mk("vm", kind="meeting", client="woodgrove"),
        mk("vp", kind="pull_request", source="github", client="woodgrove"),
        mk("u1", kind="commit", source="git"),
        mk("xx", kind="commit", source="git", client="other"),
    ]


def ids(items):
    return [i.id for i in items]


def test_select_levels():
    report, hours, unassigned = select_items(
        sample_items(), {"fabrikam": "full", "woodgrove": "summary"}, False)
    assert ids(report) == ["fc", "fe", "vc", "vp"]
    assert ids(hours) == ["fc", "fe", "vc", "ve", "vm", "vp"]
    assert ids(unassigned) == ["u1"]


def test_summary_level_drops_every_excluded_kind():
    extra = [
        mk("vchat", kind="chat", client="woodgrove"),
        mk("vtr", kind="transcript", client="woodgrove"),
        mk("vin", kind="email_received", client="woodgrove"),
        mk("vrv", kind="review", source="github", client="woodgrove"),
        mk("vji", kind="jira_issue", source="jira", client="woodgrove"),
    ]
    report, hours, _ = select_items(sample_items() + extra, {"woodgrove": "summary"}, False)
    for gone in ("vchat", "vtr", "vin", "ve", "vm"):
        assert gone not in ids(report) and gone in ids(hours)
    assert {"vc", "vp", "vrv", "vji"} <= set(ids(report))


def test_excluded_kinds_constant():
    assert LEVEL_EXCLUDED["summary"] == {"email_sent", "email_received", "meeting", "chat", "transcript"}


def test_count_dropped():
    assert count_dropped(sample_items(), {"woodgrove": "full"}) == 2 + 0 + 1  # fabrikam x2, "other" x1
    assert count_dropped(sample_items(), {"fabrikam": "full", "woodgrove": "full"}) == 1


def test_empty_client_is_unassigned():
    cfg = make_cfg(default_client="woodgrove")
    out = assign_clients([mk("c1", kind="commit", client="")], cfg)
    assert out[0].client is None
    assert apply_default_client(out, cfg)[0].client == "woodgrove"  # treated as no client: falls to the default
    out = assign_clients([mk("c2", kind="commit", client="")], make_cfg())[0]
    assert out.client is None
    report, hours, unassigned = select_items([mk("c3", kind="commit", client="")], {"woodgrove": "full"}, False)
    assert (report, hours, ids(unassigned)) == ([], [], ["c3"])


def test_hours_level_no_report_items():
    report, hours, _ = select_items(sample_items(), {"woodgrove": "hours"}, False)
    assert report == []
    assert ids(hours) == ["vc", "ve", "vm", "vp"]


def test_never_other_client():
    levels = levels_for(make_cfg(), None, "woodgrove", False)
    report, hours, unassigned = select_items(sample_items(), levels, False)
    for item in report + hours:
        assert item.client == "woodgrove"
    assert ids(unassigned) == ["u1"]


def test_combined_includes_unassigned_in_report_only():
    levels = levels_for(make_cfg(), None, None, True)
    report, hours, unassigned = select_items(sample_items(), levels, True)
    assert "u1" in ids(report) and "u1" not in ids(hours)
    assert {"ve", "vm", "fe"} <= set(ids(report))  # every client at full
    assert "xx" not in ids(report) + ids(hours)  # a client outside the config never reaches the output


def test_upcoming_items_stay_in_both_files():
    items = [mk("up", kind="meeting", client="woodgrove", flags=["upcoming"])]
    report, hours, _ = select_items(items, {"woodgrove": "full"}, False)
    assert ids(report) == ids(hours) == ["up"]


# --------------------------------------------------------------------------- levels_for

def test_levels_for_ambiguous():
    with pytest.raises(UsageError) as exc:
        levels_for(make_cfg(audiences={"board": {"clients": {"woodgrove": "summary"}}}), None, None, False)
    message = str(exc.value)
    assert message.startswith("choose an audience, a client, or --combined")
    assert "fabrikam" in message and "woodgrove" in message and "board" in message


def test_levels_for_single_client_default():
    cfg = make_cfg()
    del cfg["clients"]["fabrikam"]
    assert levels_for(cfg, None, None, False) == {"woodgrove": "full"}


def test_levels_for_choices():
    cfg = make_cfg(audiences={"board": {"clients": {"woodgrove": "summary", "fabrikam": "hours"}}})
    assert levels_for(cfg, "board", None, False) == {"woodgrove": "summary", "fabrikam": "hours"}
    assert levels_for(cfg, None, "woodgrove", False) == {"woodgrove": "full"}
    assert levels_for(cfg, None, None, True) == {"fabrikam": "full", "woodgrove": "full"}


def test_levels_for_unknown_names_list_the_valid_ones():
    cfg = make_cfg(audiences={"board": {"clients": {}}})
    with pytest.raises(UsageError, match="fabrikam, woodgrove"):
        levels_for(cfg, None, "nobody", False)
    with pytest.raises(UsageError, match="board"):
        levels_for(cfg, "nobody", None, False)


def test_levels_for_rejects_two_choices():
    with pytest.raises(UsageError):
        levels_for(make_cfg(), None, "woodgrove", True)


# --------------------------------------------------------------------------- the CLI

def mkrun(path):
    """A run folder: the folder and the run.json the scripts require."""
    path.mkdir(exist_ok=True)
    (path / "run.json").write_text("{}", encoding="utf-8")
    return path


@pytest.fixture
def home_config(tmp_path):
    import os
    from pathlib import Path

    def write(cfg):
        home = Path(os.environ["WORK_SUMMARY_HOME"])
        home.mkdir(parents=True, exist_ok=True)
        full = {"me": {"name": "Alex"}, "targets": {}, **cfg}
        (home / "config.json").write_text(json.dumps(full), encoding="utf-8")

    return write


def test_cli_end_to_end(tmp_path, run_script, home_config):
    cfg = make_cfg(audiences={"board": {"clients": {"woodgrove": "summary", "fabrikam": "full"}}})
    home_config(cfg)
    run = mkrun(tmp_path / "run")
    write_items(run / "items-git.jsonl", [
        mk("vc", kind="commit", source="git", client="woodgrove"),
        mk("fc", kind="commit", source="git", client="fabrikam"),
    ])
    write_items(run / "items-graph.jsonl", [
        mk("ve", kind="email_sent", client="woodgrove"),
        mk("u1", kind="email_received", people=["x@gmail.com"]),
        mk("vc", kind="commit", source="git", client="fabrikam", title="duplicate id"),
    ])
    write_items(run / "items-connector-fathom.jsonl", [
        mk("f1", source="fathom", title="Standup", people=["carol@woodgrove.com"]),
    ])
    r = run_script("assign.py", "--run", run, "--audience", "board")
    assert r.returncode == 0, r.stderr
    assert [i.id for i in read_items(run / "report-items.jsonl")] == ["vc", "fc"]
    hours = {i.id: i.client for i in read_items(run / "hours-items.jsonl")}
    assert hours == {"vc": "woodgrove", "fc": "fabrikam", "ve": "woodgrove", "f1": "woodgrove"}
    assert [i.id for i in read_items(run / "unassigned.jsonl")] == ["u1"]
    selection = json.loads((run / "selection.json").read_text(encoding="utf-8"))
    assert selection == {
        "mode": "audience", "name": "board", "levels": {"woodgrove": "summary", "fabrikam": "full"},
        "counts": {"woodgrove": 3, "fabrikam": 1}, "unassigned": 1,
        "dropped_other_clients": 0, "duplicate_ids": 1,
    }
    assert "unassigned: 1" in r.stdout and "woodgrove (summary): 3 items" in r.stdout
    assert "duplicate_ids: 1" in r.stdout and "dropped_other_clients: 0" in r.stdout
    # a second run ignores its own outputs
    assert run_script("assign.py", "--run", run, "--client", "woodgrove").returncode == 0
    selection = json.loads((run / "selection.json").read_text(encoding="utf-8"))
    assert selection["mode"] == "client" and selection["name"] == "woodgrove"
    assert selection["dropped_other_clients"] == 1  # fc belongs to fabrikam
    assert "dropped_other_clients: 1" in run_script("assign.py", "--run", run, "--client", "woodgrove").stdout
    assert {i.client for i in read_items(run / "hours-items.jsonl")} == {"woodgrove"}


def test_recordings_linked_to_a_multi_client_meeting_by_a_chain_never_go_to_the_default_client():
    cfg = make_cfg(default_client="woodgrove")
    joint = mk("cal", source="outlook-desktop", title="Joint review",
               people=["bob@fabrikam.com", "eve@woodgrove.com"])
    r1 = mk("fathom:r1", source="fathom", title="Joint review", people=["x@outside.com"],
            detail="Joint confidential summary")
    r2 = mk("fathom:r2", source="fathom", title="Notetaker copy", people=["x@outside.com"])
    items = merge_meetings(apply_default_client(merge_meetings(assign_clients([joint, r1, r2], cfg), cfg), cfg), cfg,
                           keep_multi_client_loose=True)
    assert all(i.client is None and "multi_client" in i.flags for i in items)
    assert [i for i in items if "Joint confidential summary" in i.detail]  # the summary is still there, unassigned


def test_keep_multi_client_loose_leaves_a_multi_client_item_unassigned():
    cfg = make_cfg()
    calendar = mk("cal", source="outlook-desktop", title="Roadmap", people=["bob@fabrikam.com"])
    recording = mk("fathom:1", source="fathom", title="Roadmap", people=[], flags=["multi_client"],
                   detail="Joint confidential summary")
    out = merge_meetings(assign_clients([calendar, recording], cfg), cfg, keep_multi_client_loose=True)
    assert sorted((i.id, i.client) for i in out) == [("cal", "fabrikam"), ("fathom:1", None)]
    assert all("Joint confidential summary" not in i.detail for i in out if i.client)
    # the default call keeps the spec behavior: the recording joins the one client whose meeting it matches
    (merged,) = merge_meetings(assign_clients([calendar, recording], cfg), cfg)
    assert merged.client == "fabrikam" and merged.detail.startswith("Joint confidential summary")


def test_cli_default_client_never_takes_another_clients_recording(tmp_path, run_script, home_config):
    home_config(make_cfg(default_client="woodgrove"))
    run = mkrun(tmp_path / "run")
    write_items(run / "items-graph.jsonl", [
        mk("cal", source="outlook-desktop", title="Flair roadmap", people=["bob@fabrikam.com"]),
    ])
    write_items(run / "items-connector-fathom.jsonl", [
        mk("fathom:1", source="fathom", title="Flair roadmap",
           start="2026-12-07T10:01:00+00:00", end="2026-12-07T10:59:00+00:00",
           people=[], detail="Fabrikam confidential summary"),
    ])
    r = run_script("assign.py", "--run", run, "--client", "woodgrove")
    assert r.returncode == 0, r.stderr
    assert "Fabrikam confidential summary" not in (run / "report-items.jsonl").read_text(encoding="utf-8")
    assert read_items(run / "report-items.jsonl") == []


def test_a_future_connector_meeting_is_flagged_upcoming_and_not_merged(tmp_path, run_script, home_config):
    home_config(make_cfg())
    run = mkrun(tmp_path / "run")
    (run / "run.json").write_text(json.dumps({"created": "2026-12-08T12:00:00+00:00"}), encoding="utf-8")
    future = dict(start="2026-12-09T10:00:00+00:00", end="2026-12-09T11:00:00+00:00")
    past = dict(start="2026-12-07T10:00:00+00:00", end="2026-12-07T11:00:00+00:00")
    write_items(run / "items-graph.jsonl", [
        mk("cal-future", client="woodgrove", flags=["upcoming"], title="Sync", **future),  # flagged by collect
        mk("cal-past", client="woodgrove", title="Review", **past),
    ])
    write_items(run / "items-connector-fathom.jsonl", [
        mk("note-future", source="fathom", title="Sync", people=["carol@woodgrove.com"], **future),  # no flag yet
        mk("note-past", source="fathom", title="Review", people=["carol@woodgrove.com"], **past),
        mk("email", kind="email_sent", source="fathom", client="woodgrove", **future),  # not a meeting: never flagged
    ])
    r = run_script("assign.py", "--run", run, "--client", "woodgrove")
    assert r.returncode == 0, r.stderr
    hours = {i.id: i for i in read_items(run / "hours-items.jsonl")}
    assert hours["note-future"].flags == ["upcoming"] and hours["cal-future"].flags == ["upcoming"]
    assert "email" in hours and "upcoming" not in hours["email"].flags
    assert "note-past" not in hours and "upcoming" not in hours["cal-past"].flags  # the past pair still merges


def test_assign_without_a_run_time_does_not_flag(tmp_path, run_script, home_config):
    home_config(make_cfg())
    run = mkrun(tmp_path / "run")  # run.json is {} here
    write_items(run / "items-connector-x.jsonl", [mk("m", source="fathom", client="woodgrove", start="2099-01-01T10:00:00+00:00", end="2099-01-01T11:00:00+00:00")])
    assert run_script("assign.py", "--run", run, "--client", "woodgrove").returncode == 0
    assert read_items(run / "hours-items.jsonl")[0].flags == []


def test_cli_failed_run_leaves_no_stale_outputs(tmp_path, run_script, home_config):
    cfg = make_cfg(audiences={"board": {"clients": {"woodgrove": "full"}}})
    home_config(cfg)
    run = mkrun(tmp_path / "run")
    write_items(run / "items-git.jsonl", [mk("vc", kind="commit", client="woodgrove")])
    outputs = ["report-items.jsonl", "hours-items.jsonl", "unassigned.jsonl", "selection.json"]
    assert run_script("assign.py", "--run", run, "--audience", "board").returncode == 0
    assert all((run / n).exists() for n in outputs)
    assert run_script("assign.py", "--run", run, "--audience", "bord").returncode == 2
    assert not any((run / n).exists() for n in outputs)
    # a bad item line after a good run also leaves nothing
    assert run_script("assign.py", "--run", run, "--audience", "board").returncode == 0
    (run / "items-bad.jsonl").write_text("{oops\n", encoding="utf-8")
    assert run_script("assign.py", "--run", run, "--audience", "board").returncode == 1
    assert not any((run / n).exists() for n in outputs)
    assert not list(run.glob("*.tmp"))
    # a conflicting command line also clears them
    (run / "items-bad.jsonl").unlink()
    assert run_script("assign.py", "--run", run, "--audience", "board").returncode == 0
    assert run_script("assign.py", "--run", run, "--audience", "board", "--combined").returncode == 2
    assert not any((run / n).exists() for n in outputs)


def test_cli_combined(tmp_path, run_script, home_config):
    home_config(make_cfg())
    run = mkrun(tmp_path / "run")
    write_items(run / "items-git.jsonl", [mk("vc", kind="commit", client="woodgrove"), mk("u1", kind="commit")])
    assert run_script("assign.py", "--run", run, "--combined").returncode == 0
    assert [i.id for i in read_items(run / "report-items.jsonl")] == ["vc", "u1"]
    selection = json.loads((run / "selection.json").read_text(encoding="utf-8"))
    assert selection["mode"] == "combined" and selection["name"] is None


def test_cli_usage_errors(tmp_path, run_script, home_config):
    home_config(make_cfg())
    run = mkrun(tmp_path / "run")
    r = run_script("assign.py", "--run", run)
    assert r.returncode == 2 and "fabrikam" in r.stderr and "woodgrove" in r.stderr
    r = run_script("assign.py", "--run", run, "--client", "nobody")
    assert r.returncode == 2 and "woodgrove" in r.stderr
    r = run_script("assign.py", "--run", run, "--audience", "nobody")
    assert r.returncode == 2
    r = run_script("assign.py", "--run", run, "--client", "woodgrove", "--combined")
    assert r.returncode == 2
    r = run_script("assign.py", "--client", "woodgrove")
    assert r.returncode == 2


def test_cli_bad_line(tmp_path, run_script, home_config):
    home_config(make_cfg())
    run = mkrun(tmp_path / "run")
    good = json.dumps({"id": "a", "source": "git", "kind": "commit", "start": "2026-12-07T10:00:00+00:00",
                       "end": None, "title": "t"})
    (run / "items-git.jsonl").write_text(good + "\n{not json\n", encoding="utf-8")
    r = run_script("assign.py", "--run", run, "--client", "woodgrove")
    assert r.returncode == 1
    assert "items-git.jsonl" in r.stderr and "line 2" in r.stderr
    assert not (run / "report-items.jsonl").exists()


def test_cli_missing_run_folder(tmp_path, run_script, home_config):
    home_config(make_cfg())
    assert run_script("assign.py", "--run", tmp_path / "nope", "--client", "woodgrove").returncode == 1


def test_cli_refuses_a_folder_that_is_not_a_run_folder(tmp_path, run_script, home_config):
    home_config(make_cfg())
    other = tmp_path / "precious"
    other.mkdir()
    for name in ("report-items.jsonl", "selection.json", "timesheet.json", "keep.txt"):
        (other / name).write_text("mine", encoding="utf-8")
    r = run_script("assign.py", "--run", other, "--client", "woodgrove")
    assert r.returncode == 1 and "run folder" in r.stderr
    # a usage error must not delete in such a folder either
    assert run_script("assign.py", "--run", other, "--client", "woodgrove", "--combined").returncode == 2
    assert sorted(p.name for p in other.iterdir()) == [
        "keep.txt", "report-items.jsonl", "selection.json", "timesheet.json"]


def test_cli_deletes_the_derived_timesheet_files(tmp_path, run_script, home_config):
    home_config(make_cfg())
    run = mkrun(tmp_path / "run")
    write_items(run / "items-git.jsonl", [mk("vc", kind="commit", client="woodgrove")])
    for name in ("timesheet-proposed.json", "timesheet.json"):
        (run / name).write_text("[]", encoding="utf-8")
    assert run_script("assign.py", "--run", run, "--client", "woodgrove").returncode == 0
    assert not (run / "timesheet-proposed.json").exists() and not (run / "timesheet.json").exists()
    # a failed run leaves none either
    for name in ("timesheet-proposed.json", "timesheet.json"):
        (run / name).write_text("[]", encoding="utf-8")
    assert run_script("assign.py", "--run", run, "--client", "nobody").returncode == 2
    assert not (run / "timesheet-proposed.json").exists() and not (run / "timesheet.json").exists()


def test_cli_usage_error_stays_exit_2_when_cleanup_fails(tmp_path, run_script, home_config):
    home_config(make_cfg())
    run = mkrun(tmp_path / "run")
    (run / "selection.json").mkdir()  # cannot be removed like a file
    r = run_script("assign.py", "--run", run, "--client", "woodgrove", "--combined")
    assert r.returncode == 2
    assert "Traceback" not in r.stderr


def test_merge_treats_an_empty_client_as_unassigned():
    a = mk("c1", client="woodgrove", people=["bob@woodgrove.com"])
    loose = mk("n1", source="fathom", client="", title="c1", people=["bob@woodgrove.com"])
    merged = merge_meetings([a, loose], make_cfg())
    assert [i.id for i in merged] == ["c1"]  # merged into the woodgrove meeting, not left in its own bucket


def test_items_of_two_clients_with_one_repo_name_are_both_kept(tmp_path):
    write_items(tmp_path / "items-github-acme.jsonl", [mk("github:acme:web:pr:12", kind="pull_request", client="acme")])
    write_items(tmp_path / "items-github-globex.jsonl", [mk("github:globex:web:pr:12", kind="pull_request", client="globex")])
    items, duplicates = read_run_items(tmp_path)
    assert len(items) == 2 and duplicates == 0
