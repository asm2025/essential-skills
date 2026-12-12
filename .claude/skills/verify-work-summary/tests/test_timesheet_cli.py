import json

import pytest

from ws import config as wsconfig
from ws import ledger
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
        ("2026-12-08", "meeting:standup", 1.0), ("2026-12-08", "repo:portal", 2.5), ("2026-12-09", "repo:api", 0.5),
    ]
    assert all(x["final_hours"] is None for x in rows)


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
    assert finals[("2026-12-08", "meeting:standup")] + finals[("2026-12-08", "repo:portal")] == 6.0
    assert finals[("2026-12-08", "meeting:standup")] == pytest.approx(6 / 3.5, abs=0.13)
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
    assert {x["client"]: x["final_hours"] for x in rows if x["date"] == "2026-12-08" and x["task_key"] != "repo:portal"} == {
        "beta": 6.0, "acme": None,
    }
    beta = [x for x in rows if x["client"] == "beta"]
    assert [x["final_hours"] for x in beta] == [6.0]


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
    run_script("timesheet.py", "adjust", "--run", run, "--row", "2", "--hours", "3")
    r = run_script("timesheet.py", "confirm", "--run", run)
    assert r.returncode == 0, r.stderr
    path = ledger_dir() / "acme" / "2026-12.json"
    assert path.is_file()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert [(x["task_key"], x["proposed_hours"], x["final_hours"]) for x in stored] == [
        ("meeting:standup", 1.0, 1.0), ("repo:portal", 2.5, 3.0), ("repo:api", 0.5, 0.5),
    ]
    assert all(x["confirmed_at"] for x in stored)
    sheet = json.loads((run / "timesheet.json").read_text(encoding="utf-8"))
    assert [x["task_key"] for x in sheet] == ["meeting:standup", "repo:portal", "repo:api"]
    assert set(sheet[0]) == {
        "date", "client", "project", "task", "task_key", "proposed_hours", "final_hours", "basis", "items",
        "confirmed_at",
    }


def test_estimate_again_reuses_final(tmp_path, run_script):
    run = build_run(tmp_path, acme_items())
    run_script("timesheet.py", "estimate", "--run", run)
    run_script("timesheet.py", "adjust", "--run", run, "--row", "2", "--hours", "3")
    run_script("timesheet.py", "confirm", "--run", run)

    r = run_script("timesheet.py", "estimate", "--run", run)
    assert r.returncode == 0, r.stderr
    rows = json.loads((run / "timesheet-proposed.json").read_text(encoding="utf-8"))
    assert [x["final_hours"] for x in rows] == [1.0, 3.0, 0.5]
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


def test_not_a_run_folder(tmp_path, run_script):
    r = run_script("timesheet.py", "estimate", "--run", tmp_path)
    assert r.returncode == 1
    assert "run.json" in r.stderr
    assert run_script("timesheet.py").returncode == 2
