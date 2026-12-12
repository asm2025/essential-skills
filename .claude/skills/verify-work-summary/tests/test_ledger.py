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
