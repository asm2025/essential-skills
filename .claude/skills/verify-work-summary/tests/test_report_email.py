import pytest

from ws.cli import UsageError
from ws.report_email import Sender, choose_sender, default_subject, parse_addresses


def mailbox(name, address, backend="outlook-desktop"):
    return {"name": name, "address": address, "backend": backend}


def make_cfg(draft_mailbox=None):
    return {
        "clients": {
            "fabrikam": {"mailboxes": [mailbox("fabrikam-mail", "me@fabrikam.com")]},
            "woodgrove": {"mailboxes": [
                mailbox("woodgrove-mail", "me@woodgrove.com"),
                mailbox("woodgrove-dup", "ME@woodgrove.com"),
                mailbox("woodgrove-graph", "me@woodgrove.io", backend="graph"),
            ]},
            "twoaddr": {"mailboxes": [mailbox("a-mail", "a@two.com"), mailbox("b-mail", "b@two.com")]},
            "bare": {"mailboxes": []},
        },
        "audiences": {"flair-manager": {"clients": {"woodgrove": "summary"}, "draft_mailbox": draft_mailbox}},
    }


def report_for(*clients, type="report", start="2026-12-07", end="2026-12-11", label="Week of Dec 7, 2026"):
    return {"type": type, "period": {"start": start, "end": end, "label": label},
            "clients": [{"client": c} for c in clients]}


def client_selection(name="woodgrove"):
    return {"mode": "client", "name": name, "levels": {name: "full"}}


def audience_selection(name="flair-manager"):
    return {"mode": "audience", "name": name, "levels": {"woodgrove": "summary"}}


def test_requested_wins_over_the_audience_mailbox():
    cfg = make_cfg(draft_mailbox="fabrikam-mail")
    sender = choose_sender(cfg, audience_selection(), "woodgrove-mail")
    assert sender == Sender("woodgrove-mail", "me@woodgrove.com", "woodgrove")


def test_audience_draft_mailbox_wins_over_the_clients_own_mailbox():
    cfg = make_cfg(draft_mailbox="fabrikam-mail")
    sender = choose_sender(cfg, audience_selection(), None)
    assert sender == Sender("fabrikam-mail", "me@fabrikam.com", "fabrikam")


def test_audience_without_draft_mailbox_falls_back_to_the_single_client_mailbox():
    sender = choose_sender(make_cfg(), audience_selection(), None)
    assert sender.name == "woodgrove-mail"


def test_audience_removed_from_the_config_has_no_draft_mailbox():
    selection = audience_selection("gone")
    assert choose_sender(make_cfg(), selection, None).name == "woodgrove-mail"


def test_one_client_with_one_address_gives_the_first_mailbox_in_config_order():
    # woodgrove-mail and woodgrove-dup differ only in case; the graph mailbox is not a candidate
    sender = choose_sender(make_cfg(), client_selection(), None)
    assert sender == Sender("woodgrove-mail", "me@woodgrove.com", "woodgrove")


def test_one_client_with_two_addresses_asks_for_the_mailbox():
    with pytest.raises(UsageError) as exc:
        choose_sender(make_cfg(), client_selection("twoaddr"), None)
    lines = str(exc.value).splitlines()
    assert lines[0] == "choose the mailbox for this draft with --mailbox:"
    assert lines[1:] == [
        "  fabrikam-mail  me@fabrikam.com  (fabrikam)",
        "  woodgrove-mail  me@woodgrove.com  (woodgrove)",
        "  woodgrove-dup  ME@woodgrove.com  (woodgrove)",
        "  a-mail  a@two.com  (twoaddr)",
        "  b-mail  b@two.com  (twoaddr)",
    ]


def test_audience_over_two_clients_asks_even_when_the_report_lists_one():
    # the report may list fewer clients than the audience covers (a week with items for one only)
    selection = {"mode": "audience", "name": "flair-manager",
                 "levels": {"fabrikam": "summary", "woodgrove": "summary"}}
    with pytest.raises(UsageError) as exc:
        choose_sender(make_cfg(), selection, None)
    assert str(exc.value).splitlines()[0] == "choose the mailbox for this draft with --mailbox:"
    assert "  woodgrove-mail  me@woodgrove.com  (woodgrove)" in str(exc.value)


def test_client_selection_still_picks_the_clients_mailbox_when_the_report_lists_it():
    sender = choose_sender(make_cfg(), client_selection(), None)
    assert sender.name == "woodgrove-mail"


def test_two_clients_ask_for_the_mailbox():
    selection = {"mode": "client", "name": "woodgrove", "levels": {"woodgrove": "full", "fabrikam": "full"}}
    with pytest.raises(UsageError, match="^choose the mailbox for this draft with --mailbox:"):
        choose_sender(make_cfg(), selection, None)


def test_a_client_without_mailboxes_asks_for_the_mailbox():
    with pytest.raises(UsageError, match="^choose the mailbox for this draft with --mailbox:"):
        choose_sender(make_cfg(), client_selection("bare"), None)


def test_no_classic_outlook_mailbox_in_the_config_at_all():
    cfg = {"clients": {"woodgrove": {"mailboxes": [mailbox("g", "g@woodgrove.com", backend="graph")]}},
           "audiences": {}}
    with pytest.raises(UsageError) as exc:
        choose_sender(cfg, client_selection(), None)
    assert str(exc.value) == "no classic Outlook mailbox in the config; add one with config.py mailbox add"


def test_requested_may_name_a_mailbox_of_a_client_the_report_does_not_cover():
    sender = choose_sender(make_cfg(), client_selection(), "fabrikam-mail")
    assert sender == Sender("fabrikam-mail", "me@fabrikam.com", "fabrikam")


def test_unknown_requested_mailbox_is_refused():
    with pytest.raises(UsageError, match="no mailbox named 'nope'"):
        choose_sender(make_cfg(), client_selection(), "nope")


def test_graph_requested_mailbox_is_refused():
    with pytest.raises(UsageError, match="drafts need classic Outlook"):
        choose_sender(make_cfg(), client_selection(), "woodgrove-graph")


def test_combined_report_is_refused_even_with_a_requested_mailbox():
    selection = {"mode": "combined", "name": None, "levels": {"woodgrove": "full"}}
    for requested in (None, "woodgrove-mail"):
        with pytest.raises(UsageError, match="combined report"):
            choose_sender(make_cfg(), selection, requested)


@pytest.mark.parametrize("clients, start, end, report_type, expected", [
    (("woodgrove",), "2026-12-07", "2026-12-11", "report", "Weekly report: Woodgrove — Week of Dec 7, 2026"),
    (("fabrikam", "woodgrove"), "2026-12-07", "2026-12-11", "report",
     "Weekly report: Fabrikam, Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-12-01", "2026-12-13", "report", "Monthly report: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-12-14", "2026-12-14", "report", "Report: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-12-07", "2026-12-11", "standup", "Standup: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-12-01", "2026-12-31", "timesheet", "Timesheet: Woodgrove — Week of Dec 7, 2026"),
    # a month-to-date period that ends on the 1st to the 7th is a week, past the 7th a month
    (("woodgrove",), "2026-12-01", "2026-12-07", "report", "Weekly report: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-12-01", "2026-12-08", "report", "Monthly report: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-12-01", "2026-12-31", "report", "Monthly report: Woodgrove — Week of Dec 7, 2026"),
    # not from the 1st, or across a month end, is no month
    (("woodgrove",), "2026-12-02", "2026-12-31", "report", "Report: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-11-30", "2026-12-06", "report", "Weekly report: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2026-11-01", "2026-12-31", "report", "Report: Woodgrove — Week of Dec 7, 2026"),
    (("woodgrove",), "2025-12-01", "2026-12-31", "report", "Report: Woodgrove — Week of Dec 7, 2026"),
])
def test_default_subject_kind(clients, start, end, report_type, expected):
    assert default_subject(report_for(*clients, type=report_type, start=start, end=end)) == expected


@pytest.mark.parametrize("start, end", [("2026-12-14", "2026-12-14"), ("2026-12-07", "2026-12-13"),
                                        ("2026-12-01", "2026-12-31")])
def test_standup_and_timesheet_subjects_ignore_the_period(start, end):
    for report_type, kind in (("standup", "Standup"), ("timesheet", "Timesheet")):
        report = report_for("woodgrove", type=report_type, start=start, end=end, label="L")
        assert default_subject(report) == f"{kind}: Woodgrove — L"


def test_default_subject_uses_the_period_label():
    report = report_for("woodgrove", start="2026-12-01", end="2026-12-13", label="December 2026")
    assert default_subject(report) == "Monthly report: Woodgrove — December 2026"
    report = report_for("woodgrove", start="2026-12-14", end="2026-12-14", label="Mon Dec 14")
    assert default_subject(report) == "Report: Woodgrove — Mon Dec 14"


def test_parse_addresses_empty_input():
    assert parse_addresses(None) == []
    assert parse_addresses("") == []


def test_parse_addresses_skips_empties_drops_case_folded_duplicates_and_keeps_order():
    assert parse_addresses("a@x.com; ; A@x.com, Name <b@y.com>,") == ["a@x.com", "b@y.com"]
    assert parse_addresses("b@y.com,a@x.com;B@Y.com") == ["b@y.com", "a@x.com"]


def test_parse_addresses_refuses_an_entry_that_is_not_an_address():
    with pytest.raises(UsageError, match="'not-an-address'"):
        parse_addresses("a@x.com, not-an-address")


def test_parse_addresses_error_hints_at_the_separators_for_a_display_name_with_a_comma():
    with pytest.raises(UsageError) as exc:
        parse_addresses("Doe, John <j@x.com>")
    assert str(exc.value) == ("'Doe' is not an email address (entries are separated by commas or semicolons, "
                              "so a display name may not contain one)")
