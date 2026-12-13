import json

import pytest

from ws import config as wsconfig
from ws import ledger
from ws.hours import Row
from ws.items import Item, write_items
from ws.paths import ledger_dir

CREATED = "2026-12-12T12:00:00+00:00"


def build_config(clients=("acme",)):
    cfg = wsconfig.default_config()
    for name in clients:
        cfg["clients"][name] = {"domains": [], "timezone": "UTC", "work_week": ["mon", "tue", "wed", "thu", "fri"]}
    wsconfig.fill_defaults(cfg)
    wsconfig.save_config(cfg)


def item(id, kind, start, end=None, client="acme", **kw):
    kw.setdefault("source", "git")
    kw.setdefault("title", id)
    return Item(id=id, kind=kind, start=start, end=end, client=client, **kw)


def build_run(tmp_path, items, clients=("acme",), created=CREATED):
    build_config(clients)
    run = tmp_path / "run"
    run.mkdir()
    meta = {
        "created": created,
        "args": {},
        "clients": {c: {"start": "2026-12-07T00:00:00+00:00", "end": "2026-12-12T00:00:00+00:00", "tz": "UTC",
                        "workdays": [], "upcoming_end": None} for c in clients},
    }
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    write_items(run / "hours-items.jsonl", items)
    selection = {"mode": "client", "name": clients[0], "levels": {c: "full" for c in clients}}
    (run / "selection.json").write_text(json.dumps(selection), encoding="utf-8")
    return run


def acme_items():
    return [
        item("c1", "commit", "2026-12-08T10:00:00+00:00", project="portal"),
        item("c1b", "commit", "2026-12-08T11:00:00+00:00", project="portal"),
        item("c2", "commit", "2026-12-08T12:00:00+00:00", project="portal"),
        item("m1", "meeting", "2026-12-08T14:00:00+00:00", "2026-12-08T15:00:00+00:00", title="Standup", source="graph"),
        item("c3", "commit", "2026-12-09T09:00:00+00:00", project="api"),
    ]


def table_lines(out):
    return [line for line in out.splitlines() if line[:1].isdigit()]


def test_estimate_prints_numbered_rows(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    header = r.stdout.splitlines()[0].split()
    assert header[:7] == ["#", "date", "client", "task", "proposed", "final", "basis"]
    assert len(table_lines(r.stdout)) == 3
    assert table_lines(r.stdout)[0].split()[:3] == ["1", "2026-12-08", "acme"]
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert [(x["date"], x["task_key"], x["proposed_hours"]) for x in rows] == [
        ("2026-12-08", "repo:portal", 2.5), ("2026-12-08", "meeting:standup", 1.0), ("2026-12-09", "repo:api", 0.5),
    ]
    assert all(x["final_hours"] is None for x in rows)


def test_estimate_uses_the_run_period(tmp_path, run_script):
    run = build_run(tmp_path, [item("c1", "commit", "2026-12-07T00:10:00+00:00", project="portal")])
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert [x["date"] for x in rows] == ["2026-12-07"]


def test_estimate_without_a_client_period_exits_1(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    del meta["clients"]["acme"]["start"]
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 1 and "no valid period for client 'acme'" in r.stderr


def test_a_client_without_items_needs_no_period(tmp_path, run_script):
    run = build_run(tmp_path, acme_items(), clients=("acme", "globex"))
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    del meta["clients"]["globex"]["start"]
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    assert run_script("timesheet.py", "estimate", "--run", run).returncode == 0


def test_estimate_ignores_items_after_run_creation(tmp_path, run_script):
    items = acme_items() + [
        item("m9", "meeting", "2026-12-20T10:00:00+00:00", "2026-12-20T11:00:00+00:00", title="Later", source="graph")
    ]
    run = build_run(tmp_path, items)
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    assert len(table_lines(r.stdout)) == 3


def test_estimate_needs_hours_items(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    (run / "hours-items.jsonl").unlink()
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 1
    assert "hours-items.jsonl" in r.stderr


def test_adjust_day_total_spreads(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    r = run_script("timesheet.py", "adjust", "--run", run, "--day", "2026-12-08", "--total", "6")
    assert r.returncode == 0, r.stderr
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    finals = {(x["date"], x["task_key"]): x["final_hours"] for x in rows}
    # 6h in proportion to 2.5h and 1h is 4.2857h and 1.7143h, rounded to 0.25h.
    assert finals[("2026-12-08", "repo:portal")] == 4.25
    assert finals[("2026-12-08", "meeting:standup")] == 1.75
    assert finals[("2026-12-09", "repo:api")] is None


def test_adjust_row(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    r = run_script("timesheet.py", "adjust", "--run", run, "--row", "3", "--hours", "2")
    assert r.returncode == 0, r.stderr
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert [x["final_hours"] for x in rows] == [None, None, 2.0]
    assert run_script("timesheet.py", "adjust", "--run", run, "--row", "9", "--hours", "2").returncode == 2


def test_adjust_day_needs_client_when_ambiguous(tmp_path, run_script):
    items = acme_items() + [
        item("b1", "meeting", "2026-12-08T10:00:00+00:00", "2026-12-08T11:00:00+00:00", client="beta",
             title="Beta sync", source="graph"),
    ]
    run = build_run(tmp_path, items, clients=("acme", "beta"))
    run_script("timesheet.py", "estimate", "--run", run)
    r = run_script("timesheet.py", "adjust", "--run", run, "--day", "2026-12-08", "--total", "6")
    assert r.returncode == 2
    assert "acme" in r.stderr and "beta" in r.stderr
    ok = run_script("timesheet.py", "adjust", "--run", run, "--day", "2026-12-08", "--client", "beta", "--total", "6")
    assert ok.returncode == 0, ok.stderr
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    beta = {x["task_key"]: x["final_hours"] for x in rows if x["client"] == "beta"}
    assert beta == {"meeting:beta sync": 6.0}
    acme = [x["final_hours"] for x in rows if x["client"] == "acme"]
    assert acme == [None, None, None]


def test_adjust_argument_combinations(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    assert run_script("timesheet.py", "adjust", "--run", run).returncode == 2
    assert run_script("timesheet.py", "adjust", "--run", run, "--day", "2026-12-08").returncode == 2
    assert run_script("timesheet.py", "adjust", "--run", run, "--row", "1", "--total", "2").returncode == 2
    assert run_script("timesheet.py", "adjust", "--run", run, "--day", "2026-12-08", "--total", "-1").returncode == 2
    assert run_script("timesheet.py", "adjust", "--run", run, "--day", "2026-12-30", "--total", "2").returncode == 2


def test_confirm_writes_ledger_and_timesheet(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "adjust", "--run", run, "--row", "1", "--hours", "3")
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 0, r.stderr
    path = ledger_dir() / "acme" / "2026-12.json"
    assert path.is_file()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert [(x["task_key"], x["proposed_hours"], x["final_hours"]) for x in stored] == [
        ("repo:portal", 2.5, 3.0), ("meeting:standup", 1.0, 1.0), ("repo:api", 0.5, 0.5),
    ]
    assert all(x["confirmed_at"] for x in stored)
    sheet = json.loads((run / "timesheet.json").read_text(encoding="utf-8"))
    assert [x["task_key"] for x in sheet] == ["repo:portal", "meeting:standup", "repo:api"]
    assert set(sheet[0]) == {
        "date", "client", "project", "task", "task_key", "proposed_hours", "final_hours", "basis", "items",
        "confirmed_at",
    }


def test_estimate_again_reuses_final(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "adjust", "--run", run, "--row", "1", "--hours", "3")
    run_script("timesheet.py", "confirm", "--run", run)

    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert [x["final_hours"] for x in rows] == [3.0, 1.0, 0.5]
    assert not any(x["new"] for x in rows)

    items = acme_items() + [item("c4", "commit", "2026-12-08T12:30:00+00:00", project="portal")]
    write_items(run / "hours-items.jsonl", items)
    r = run_script("timesheet.py", "estimate", "--run", run)
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    flagged = [x["task_key"] for x in rows if x["new"]]
    assert flagged == ["repo:portal"]
    assert "new" in r.stdout


def test_ledger_list_show_remove(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "confirm", "--run", run)

    r = run_script("timesheet.py", "ledger", "list")
    assert r.returncode == 0, r.stderr
    assert "acme" in r.stdout and "2026-12" in r.stdout
    assert run_script("timesheet.py", "ledger", "list", "--client", "nobody").stdout.strip() == "no ledger entries"

    r = run_script("timesheet.py", "ledger", "show", "--client", "acme", "--month", "2026-12")
    assert r.returncode == 0, r.stderr
    assert "repo:portal" in r.stdout and "2026-12-09" in r.stdout

    r = run_script("timesheet.py", "ledger", "remove", "--client", "acme", "--date", "2026-12-08")
    assert r.returncode == 0, r.stderr
    assert "removed 2" in r.stdout
    assert [x["date"] for x in ledger.load("acme", "2026-12")] == ["2026-12-09"]

    r = run_script("timesheet.py", "estimate", "--run", run)
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert [x["final_hours"] for x in rows] == [None, None, 0.5]


def test_ledger_remove_needs_a_filter(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "confirm", "--run", run)
    r = run_script("timesheet.py", "ledger", "remove", "--client", "acme")
    assert r.returncode == 2
    assert len(ledger.load("acme", "2026-12")) == 3
    r = run_script("timesheet.py", "ledger", "remove", "--client", "acme", "--all")
    assert r.returncode == 0, r.stderr
    assert ledger.load("acme", "2026-12") == []


def test_bad_month_is_a_usage_error(tmp_path, run_script):
    assert run_script("timesheet.py", "ledger", "show", "--client", "acme", "--month", "December").returncode == 2
    r = run_script("timesheet.py", "ledger", "remove", "--client", "acme", "--month", "2026-13")
    assert r.returncode == 2
    assert "YYYY-MM" in r.stderr


@pytest.mark.parametrize("created", [None, "yesterday", 5])
def test_bad_created_is_a_runtime_error(tmp_path, run_script, created):
    run = build_run(tmp_path, acme_items())
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    meta["created"] = created
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 1
    assert "run.json" in r.stderr and "created" in r.stderr
    assert not (run / "timesheet-proposed.json").exists()


def test_new_flag_on_a_non_commit_item(tmp_path, run_script):
    worklog = item("w1", "jira_worklog", "2026-12-08T09:00:00+00:00", "2026-12-08T11:00:00+00:00",
                   refs=["PMNV-7"], source="jira", title="Fix login")
    run = build_run(tmp_path, [worklog])
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "confirm", "--run", run)
    pull_request = item("p1", "pull_request", "2026-12-08T13:00:00+00:00", refs=["PMNV-7"], project="portal")
    write_items(run / "hours-items.jsonl", [worklog, pull_request])
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert [(x["task_key"], x["items"], x["new"], x["final_hours"]) for x in rows] == [
        ("PMNV-7", ["w1", "p1"], True, 2.0)
    ]
    assert r.stdout.splitlines()[1].rstrip().endswith("new")


def test_not_a_run_folder(tmp_path, run_script):
    r = run_script("timesheet.py", "estimate", "--run", tmp_path)
    assert r.returncode == 1
    assert "run.json" in r.stderr
    assert run_script("timesheet.py").returncode == 2


def test_confirm_twice_replaces_the_period_in_the_ledger(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    assert run_script("timesheet.py", "estimate", "--run", run).returncode == 0
    assert run_script("timesheet.py", "confirm", "--run", run).returncode == 0
    write_items(run / "hours-items.jsonl", [item("c3", "commit", "2026-12-09T09:00:00+00:00", project="api")])
    assert run_script("timesheet.py", "estimate", "--run", run).returncode == 0
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 0, r.stderr
    assert "acme: removed 2 ledger rows of 2026-12-07..2026-12-11 that this confirmation no longer has" in r.stdout
    assert [(x["date"], x["task_key"]) for x in ledger.load("acme", "2026-12")] == [("2026-12-09", "repo:api")]


def test_confirm_clears_a_client_whose_rows_all_went_away(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "confirm", "--run", run)
    write_items(run / "hours-items.jsonl", [])
    run_script("timesheet.py", "estimate", "--run", run)
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 0, r.stderr
    assert "acme: removed 3 ledger rows" in r.stdout
    assert ledger.load("acme", "2026-12") == []


def test_confirm_does_not_report_rows_it_replaces(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "confirm", "--run", run)
    run_script("timesheet.py", "estimate", "--run", run)
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 0, r.stderr
    assert "removed" not in r.stdout


def test_confirm_with_rows_but_no_client_period_exits_1_and_writes_nothing(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    del meta["clients"]["acme"]["start"]
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 1 and "no valid period for client 'acme'" in r.stderr
    assert not (run / "timesheet.json").exists()
    assert ledger.load("acme", "2026-12") == []


def test_confirm_skips_a_client_with_no_rows_and_no_period(tmp_path, run_script):
    run = build_run(tmp_path, acme_items(), clients=("acme", "globex"))
    run_script("timesheet.py", "estimate", "--run", run)
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    del meta["clients"]["globex"]["start"]
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 0, r.stderr
    assert len(ledger.load("acme", "2026-12")) == 3


def test_confirm_keeps_ledger_rows_outside_the_period(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    ledger.upsert([Row(date="2026-12-01", client="acme", project="portal", task="portal", task_key="repo:portal",
                       proposed_hours=2.0, basis="b", final_hours=2.0, items=["old"])], "t0")
    run_script("timesheet.py", "estimate", "--run", run)
    assert run_script("timesheet.py", "confirm", "--run", run).returncode == 0
    assert [x["date"] for x in ledger.load("acme", "2026-12")] == ["2026-12-01", "2026-12-08", "2026-12-08", "2026-12-09"]


def test_confirm_uses_the_clients_zone_for_the_period_days(tmp_path, run_script):
    # 2026-12-07T00:00 in Cairo (+02:00) is 2026-12-06T22:00Z; the period is Dec 7 to Dec 11 there.
    run = build_run(tmp_path, [item("c1", "commit", "2026-12-07T08:00:00+00:00", project="portal")])
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    meta["clients"]["acme"].update(start="2026-12-06T22:00:00+00:00", end="2026-12-11T22:00:00+00:00",
                                   tz="Africa/Cairo")
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    ledger.upsert([Row(date="2026-12-11", client="acme", project="p", task="p", task_key="x:late",
                       proposed_hours=1.0, basis="b", final_hours=1.0, items=["o"]),
                   Row(date="2026-12-12", client="acme", project="p", task="p", task_key="x:after",
                       proposed_hours=1.0, basis="b", final_hours=1.0, items=["o"])], "t0")
    run_script("timesheet.py", "estimate", "--run", run)
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 0, r.stderr
    assert "removed 1 ledger rows of 2026-12-07..2026-12-11" in r.stdout
    assert [x["task_key"] for x in ledger.load("acme", "2026-12")] == ["repo:portal", "x:after"]


def test_dropped_row_is_left_out_of_timesheet_json(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "adjust", "--run", run, "--row", "1", "--hours", "0")
    run_script("timesheet.py", "confirm", "--run", run)
    sheet = json.loads((run / "timesheet.json").read_text(encoding="utf-8"))
    assert len(sheet) == 2 and all(r["final_hours"] > 0 for r in sheet)
    assert any(r["final_hours"] == 0 for r in ledger.load("acme", "2026-12"))
    run_script("timesheet.py", "estimate", "--run", run)
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert rows[0]["final_hours"] == 0


def test_estimate_and_adjust_delete_a_stale_timesheet(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "confirm", "--run", run)
    assert (run / "timesheet.json").exists()
    run_script("timesheet.py", "adjust", "--run", run, "--row", "1", "--hours", "3")
    assert not (run / "timesheet.json").exists()
    run_script("timesheet.py", "confirm", "--run", run)
    assert (run / "timesheet.json").exists()
    assert run_script("timesheet.py", "estimate", "--run", run).returncode == 0
    assert not (run / "timesheet.json").exists()


def test_confirm_without_selection_exits_1(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    (run / "selection.json").unlink()
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 1 and "no selection.json; run assign.py --run" in r.stderr
    assert not (run / "timesheet.json").exists()


PREVIEW = "acme: confirming will remove 2 ledger rows of 2026-12-07..2026-12-11 that this estimate no longer has"


def confirmed_run_with_fewer_items(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    assert run_script("timesheet.py", "estimate", "--run", run).returncode == 0
    assert run_script("timesheet.py", "confirm", "--run", run).returncode == 0
    write_items(run / "hours-items.jsonl", [item("c3", "commit", "2026-12-09T09:00:00+00:00", project="api")])
    return run


def test_estimate_previews_the_rows_confirm_would_remove(tmp_path, run_script):
    run = confirmed_run_with_fewer_items(tmp_path, run_script)
    before = ledger.load("acme", "2026-12")
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    assert PREVIEW in r.stdout
    assert ledger.load("acme", "2026-12") == before


def test_adjust_previews_the_rows_confirm_would_remove(tmp_path, run_script):
    run = confirmed_run_with_fewer_items(tmp_path, run_script)
    run_script("timesheet.py", "estimate", "--run", run)
    before = ledger.load("acme", "2026-12")
    r = run_script("timesheet.py", "adjust", "--run", run, "--row", "1", "--hours", "1")
    assert r.returncode == 0, r.stderr
    assert PREVIEW in r.stdout
    assert ledger.load("acme", "2026-12") == before


def test_estimate_prints_no_preview_when_nothing_would_be_removed(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "confirm", "--run", run)
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    assert "confirming will remove" not in r.stdout


def test_estimate_without_selection_skips_the_preview(tmp_path, run_script):
    run = confirmed_run_with_fewer_items(tmp_path, run_script)
    (run / "selection.json").unlink()
    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    assert "confirming will remove" not in r.stdout


def test_adjust_with_a_corrupt_run_json_still_writes_the_proposal_and_exits_0(tmp_path, run_script):
    run = confirmed_run_with_fewer_items(tmp_path, run_script)
    run_script("timesheet.py", "estimate", "--run", run)
    (run / "run.json").write_text("{not json", encoding="utf-8")
    r = run_script("timesheet.py", "adjust", "--run", run, "--row", "1", "--hours", "1")
    assert r.returncode == 0, r.stderr
    assert "confirming will remove" not in r.stdout
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert rows[0]["final_hours"] == 1


def test_confirm_with_rows_for_a_client_not_in_selection_exits_1(tmp_path, run_script):
    items = acme_items() + [item("g1", "commit", "2026-12-08T10:00:00+00:00", client="globex", project="shop")]
    run = build_run(tmp_path, items, clients=("acme", "globex"))
    assert run_script("timesheet.py", "estimate", "--run", run).returncode == 0
    selection = {"mode": "client", "name": "acme", "levels": {"acme": "full"}}
    (run / "selection.json").write_text(json.dumps(selection), encoding="utf-8")
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 1
    assert "timesheet-proposed.json has rows for clients not in selection.json: globex" in r.stderr
    assert not (run / "timesheet.json").exists()
    assert ledger.load("acme", "2026-12") == []


def test_confirm_with_rows_for_a_client_without_a_time_zone_exits_1(tmp_path, run_script):
    # The client left the config after the run and its run.json entry has no tz: no zone is known for it.
    items = acme_items() + [item("g1", "commit", "2026-12-08T10:00:00+00:00", client="ghost", project="shop")]
    run = build_run(tmp_path, items, clients=("acme", "ghost"))
    assert run_script("timesheet.py", "estimate", "--run", run).returncode == 0
    build_config(("acme",))
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    del meta["clients"]["ghost"]["tz"]
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 1
    assert "no time zone for client 'ghost' in the config or run.json" in r.stderr
    assert not (run / "timesheet.json").exists()
    assert ledger.load("acme", "2026-12") == []
