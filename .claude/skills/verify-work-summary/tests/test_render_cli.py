import json
import re

from ws import config as wsconfig
from ws.items import Item, write_items

ITEM = Item(id="git:portal:3f2a9c1", kind="commit", start="2026-12-08T10:00:00+00:00", end=None, client="vigilix",
            source="git", title="Add login")


def make_run(tmp_path, report, mode="client", name="vigilix", levels=None, timesheet=None):
    run = tmp_path / "run"
    run.mkdir()
    write_items(run / "report-items.jsonl", [ITEM])
    selection = {"mode": mode, "name": name, "levels": levels or {"vigilix": "full"}, "counts": {},
                 "unassigned": 0, "dropped_other_clients": 0, "duplicate_ids": []}
    (run / "selection.json").write_text(json.dumps(selection), encoding="utf-8")
    states = [{"source": "git", "client": "vigilix", "target": "", "status": "ok", "count": 1, "reason": None}]
    (run / "sources.json").write_text(json.dumps(states), encoding="utf-8")
    if timesheet is not None:
        (run / "timesheet.json").write_text(json.dumps(timesheet), encoding="utf-8")
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return run, path


def good_report(items=("git:portal:3f2a9c1",), type="report", sections=None):
    sections = {"highlights": [{"text": "Shipped login — إطلاق", "items": list(items), "tag": None, "link": None}]} \
        if sections is None else sections
    return {"version": 1, "type": type, "language": "English",
            "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "Week of Dec 7, 2026"},
            "clients": [{"client": "vigilix", "level": "full", "hours_total": 3.0, "sections": sections}]}


def test_chat_prints_markdown(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "chat", "--run", run, "--report", path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "Sources: git ok (1)"
    assert "- Shipped login — إطلاق" in result.stdout


def test_chat_lists_every_validation_error(tmp_path, run_script):
    report = good_report(items=("hours-only", "another-foreign"))
    report["clients"][0]["sections"]["bogus"] = []
    run, path = make_run(tmp_path, report)
    result = run_script("render.py", "chat", "--run", run, "--report", path)
    assert result.returncode == 1
    assert result.stdout == ""
    for needle in ("hours-only", "another-foreign", "bogus"):
        assert needle in result.stderr


def test_missing_required_file_names_it(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    (run / "sources.json").unlink()
    result = run_script("render.py", "chat", "--run", run, "--report", path)
    assert result.returncode == 1 and "sources.json" in result.stderr


def test_timesheet_needs_timesheet_json(tmp_path, run_script):
    report = good_report(type="timesheet", sections={})
    run, path = make_run(tmp_path, report)
    result = run_script("render.py", "chat", "--run", run, "--report", path)
    assert result.returncode == 1 and "timesheet.json" in result.stderr


def test_timesheet_rows_outside_selection_refused(tmp_path, run_script):
    rows = [{"date": "2026-12-07", "client": "other", "project": "", "task": "t", "final_hours": 1, "basis": "b"}]
    run, path = make_run(tmp_path, good_report(type="timesheet", sections={}), timesheet=rows)
    result = run_script("render.py", "chat", "--run", run, "--report", path)
    assert result.returncode == 1 and "other" in result.stderr


def test_timesheet_chat(tmp_path, run_script):
    rows = [{"date": "2026-12-07", "client": "vigilix", "project": "Portal", "task": "Login", "task_key": "",
             "proposed_hours": 2, "final_hours": 2.5, "basis": "meeting 45m", "items": [], "confirmed_at": "x"}]
    run, path = make_run(tmp_path, good_report(type="timesheet", sections={}), timesheet=rows)
    result = run_script("render.py", "chat", "--run", run, "--report", path)
    assert result.returncode == 0, result.stderr
    assert "| 2026-12-07 | Vigilix | Portal | Login | 2.5 | meeting 45m |" in result.stdout
    assert "| **Total** |  |  |  | **2.5** |  |" in result.stdout


def test_file_md_path_gets_timestamp_and_matches_chat(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    out = tmp_path / "out" / "weekly.md"
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", out)
    assert result.returncode == 0, result.stderr
    match = re.fullmatch(r"OK: wrote (.+)", result.stdout.strip())
    written = (tmp_path / "out").iterdir()
    files = list(written)
    assert len(files) == 1 and re.fullmatch(r"\d{14}-weekly\.md", files[0].name)
    assert str(files[0]) == match.group(1)
    chat = run_script("render.py", "chat", "--run", run, "--report", path)
    assert files[0].read_bytes().decode("utf-8") == chat.stdout
    assert b"\r" not in files[0].read_bytes()


def test_file_md_bare_type_uses_output_dir_and_name(tmp_path, run_script):
    cfg = wsconfig.default_config()
    cfg["settings"]["output_dir"] = str(tmp_path / "reports")
    wsconfig.save_config(cfg)
    run, path = make_run(tmp_path, good_report(), mode="audience", name="board")
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", "md")
    assert result.returncode == 0, result.stderr
    (written,) = (tmp_path / "reports").iterdir()
    assert re.fullmatch(r"\d{14}-report-board\.md", written.name)


def test_file_md_combined_name(tmp_path, run_script):
    cfg = wsconfig.default_config()
    cfg["settings"]["output_dir"] = str(tmp_path / "reports")
    wsconfig.save_config(cfg)
    run, path = make_run(tmp_path, good_report(), mode="combined", name=None)
    assert run_script("render.py", "file", "--run", run, "--report", path, "--out", "md").returncode == 0
    (written,) = (tmp_path / "reports").iterdir()
    assert written.name.endswith("-report-combined.md")


def test_file_md_overwrite_and_append(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    target = tmp_path / "notes.md"
    target.write_text("old\r\nlines\r\n", encoding="utf-8", newline="")
    appended = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--append")
    assert appended.returncode == 0, appended.stderr
    chat = run_script("render.py", "chat", "--run", run, "--report", path).stdout
    assert target.read_bytes().decode("utf-8") == "old\r\nlines\n\n" + chat
    replaced = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--overwrite")
    assert replaced.returncode == 0
    assert target.read_bytes().decode("utf-8") == chat
    missing = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "no.md", "--append")
    assert missing.returncode == 2


def test_file_validation_failure_writes_nothing(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report(items=("foreign",)))
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "x" / "r.md")
    assert result.returncode == 1 and "foreign" in result.stderr
    assert not (tmp_path / "x").exists()


def test_target_and_unfinished_formats_are_usage_errors(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    target = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "a.md",
                        "--target", "weekly")
    assert target.returncode == 2 and "targets need .xlsx or .csv" in target.stderr
    for name in ("a.xlsx", "a.csv"):
        result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / name)
        assert result.returncode == 2 and "not supported yet" in result.stderr
    pdf = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "a.pdf")
    assert pdf.returncode == 2


def test_append_and_overwrite_exclusive(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "a.md",
                        "--append", "--overwrite")
    assert result.returncode == 2
