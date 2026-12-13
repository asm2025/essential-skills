import json
import os

import pytest

from ws import ledger
from ws.cli import RuntimeFailure
from ws.hours import Row
from ws.paths import ledger_dir


def mkrow(items, final=None, key="repo:portal", date="2026-12-07", client="acme", proposed=2.0):
    return Row(
        date=date, client=client, project="portal", task="portal", task_key=key, proposed_hours=proposed,
        basis="commits 10:00\u201312:00, estimated", final_hours=final, items=list(items),
    )


def test_missing_file_loads_empty():
    assert ledger.load("acme", "2026-12") == []


def test_reuse_and_new():
    confirmed = mkrow(["c1", "c2"], final=3.0)
    ledger.upsert([confirmed], "2026-12-08T09:00:00+00:00")
    path = ledger_dir() / "acme" / "2026-12.json"
    assert path.is_file()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert set(stored[0]) == {
        "date", "client", "project", "task", "task_key", "proposed_hours", "final_hours", "basis", "items",
        "confirmed_at",
    }

    same = ledger.reuse([mkrow(["c1", "c2"])])[0]
    assert same.final_hours == 3.0 and same.new is False

    more = ledger.reuse([mkrow(["c1", "c2", "c3"])])[0]
    assert more.final_hours == 3.0 and more.new is True

    other_task = ledger.reuse([mkrow(["c1"], key="repo:api")])[0]
    assert other_task.final_hours is None and other_task.new is False


def test_upsert_replaces_same_key_and_sorts():
    ledger.upsert([mkrow(["c1"], final=1.0), mkrow(["m1"], final=2.0, key="meeting:sync", date="2026-12-01")], "t1")
    ledger.upsert([mkrow(["c1", "c9"], final=4.0)], "t2")
    rows = ledger.load("acme", "2026-12")
    assert [(r["date"], r["task_key"], r["final_hours"], r["confirmed_at"]) for r in rows] == [
        ("2026-12-01", "meeting:sync", 2.0, "t1"), ("2026-12-07", "repo:portal", 4.0, "t2"),
    ]


def test_upsert_splits_months():
    ledger.upsert([mkrow(["a"], final=1.0, date="2026-11-30"), mkrow(["b"], final=1.0, date="2026-12-01")], "t")
    assert len(ledger.load("acme", "2026-11")) == 1
    assert len(ledger.load("acme", "2026-12")) == 1


def test_upsert_needs_final_hours():
    with pytest.raises(RuntimeFailure):
        ledger.upsert([mkrow(["c1"])], "t")


def test_remove_by_date():
    ledger.upsert([
        mkrow(["a"], final=1.0, date="2026-12-07"), mkrow(["b"], final=1.0, date="2026-12-08"),
        mkrow(["c"], final=1.0, key="repo:api", date="2026-12-08"),
    ], "t")
    assert ledger.remove("acme", "2026-12-08", None, None) == 2
    assert [r["date"] for r in ledger.load("acme", "2026-12")] == ["2026-12-07"]
    assert ledger.remove("acme", "2026-12-08", None, None) == 0


def test_remove_by_task_across_months_and_empty_file_deleted():
    ledger.upsert([mkrow(["a"], final=1.0, date="2026-11-30"), mkrow(["b"], final=1.0, date="2026-12-01")], "t")
    assert ledger.remove("acme", None, "repo:portal", None) == 2
    assert not (ledger_dir() / "acme" / "2026-11.json").exists()
    assert ledger.load("acme", "2026-12") == []


def test_remove_by_month():
    ledger.upsert([mkrow(["a"], final=1.0, date="2026-11-30"), mkrow(["b"], final=1.0, date="2026-12-01")], "t")
    assert ledger.remove("acme", None, None, "2026-12") == 1
    assert len(ledger.load("acme", "2026-11")) == 1


def test_atomic_save(monkeypatch):
    calls = []
    real_replace = os.replace

    def spy(src, dst):
        calls.append((os.fspath(src), os.fspath(dst)))
        assert os.path.exists(src) and not os.path.exists(dst)
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    ledger.save("acme", "2026-12", [{"date": "2026-12-07"}])
    assert len(calls) == 1
    src, dst = calls[0]
    assert dst == str(ledger_dir() / "acme" / "2026-12.json")
    assert src != dst and os.path.dirname(src) == os.path.dirname(dst)
    assert ledger.load("acme", "2026-12") == [{"date": "2026-12-07"}]
    assert [p.name for p in (ledger_dir() / "acme").iterdir()] == ["2026-12.json"]


def test_bad_names_and_corrupt_file():
    with pytest.raises(RuntimeFailure):
        ledger.load("../evil", "2026-12")
    with pytest.raises(RuntimeFailure):
        ledger.load("acme", "December")
    path = ledger_dir() / "acme" / "2026-12.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeFailure):
        ledger.load("acme", "2026-12")


def test_replace_period_deletes_the_client_period_and_writes_the_rows():
    ledger.upsert([
        mkrow(["a"], final=1.0, date="2026-11-30"), mkrow(["b"], final=1.0, date="2026-12-07"),
        mkrow(["c"], final=1.0, key="repo:api", date="2026-12-08"), mkrow(["d"], final=1.0, date="2026-12-20"),
        mkrow(["e"], final=1.0, date="2026-12-08", client="globex"),
    ], "t1")
    replaced = ledger.replace_period(
        "acme", "2026-12-07", "2026-12-11", [mkrow(["b"], final=3.0, date="2026-12-07")], "t2")
    assert replaced == 1  # repo:api on 2026-12-08 is gone and not replaced; the 2026-12-07 row is replaced
    rows = ledger.load("acme", "2026-12")
    assert [(r["date"], r["task_key"], r["final_hours"]) for r in rows] == [
        ("2026-12-07", "repo:portal", 3.0), ("2026-12-20", "repo:portal", 1.0)]
    assert len(ledger.load("acme", "2026-11")) == 1
    assert len(ledger.load("globex", "2026-12")) == 1


def test_replace_period_without_rows_clears_the_period_and_deletes_empty_files():
    ledger.upsert([mkrow(["a"], final=1.0, date="2026-12-07")], "t1")
    assert ledger.replace_period("acme", "2026-12-07", "2026-12-11", [], "t2") == 1
    assert not (ledger_dir() / "acme" / "2026-12.json").exists()
    assert ledger.replace_period("acme", "2026-12-07", "2026-12-11", [], "t2") == 0


def test_replace_period_spans_months_and_includes_both_end_days():
    ledger.upsert([
        mkrow(["a"], final=1.0, date="2026-11-30"), mkrow(["b"], final=1.0, date="2026-12-01"),
        mkrow(["c"], final=1.0, date="2026-12-02"), mkrow(["d"], final=1.0, date="2026-11-29"),
    ], "t1")
    assert ledger.replace_period("acme", "2026-11-30", "2026-12-01", [], "t2") == 2
    assert [r["date"] for r in ledger.load("acme", "2026-11")] == ["2026-11-29"]
    assert [r["date"] for r in ledger.load("acme", "2026-12")] == ["2026-12-02"]


def test_replace_period_needs_final_hours_and_writes_nothing_then():
    ledger.upsert([mkrow(["a"], final=1.0, date="2026-12-07")], "t1")
    with pytest.raises(RuntimeFailure):
        ledger.replace_period("acme", "2026-12-07", "2026-12-11", [mkrow(["b"])], "t2")
    assert len(ledger.load("acme", "2026-12")) == 1


def test_unreplaced_in_period_counts_without_writing():
    ledger.upsert([
        mkrow(["a"], final=1.0, date="2026-11-30"), mkrow(["b"], final=1.0, date="2026-12-07"),
        mkrow(["c"], final=1.0, key="repo:api", date="2026-12-08"), mkrow(["d"], final=1.0, date="2026-12-20"),
        mkrow(["e"], final=1.0, key="repo:api", date="2026-12-09", client="globex"),
    ], "t1")
    before = ledger.load("acme", "2026-12")
    rows = [mkrow(["b"], date="2026-12-07")]  # no final_hours needed: only date and task_key count
    assert ledger.unreplaced_in_period("acme", "2026-12-07", "2026-12-11", rows) == 1
    assert ledger.unreplaced_in_period("acme", "2026-12-07", "2026-12-11", []) == 2
    assert ledger.unreplaced_in_period("acme", "2026-11-30", "2026-12-07", []) == 2  # spans months, both ends
    assert ledger.unreplaced_in_period("nobody", "2026-12-07", "2026-12-11", []) == 0
    assert ledger.load("acme", "2026-12") == before
