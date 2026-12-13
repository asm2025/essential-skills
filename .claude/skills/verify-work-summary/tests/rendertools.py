"""Run folders, reports, and draft plumbing shared by the render.py tests (test_render_cli.py and the
privacy test in test_report.py)."""
import json
from pathlib import Path

from ws import config as wsconfig
from ws.items import Item, write_items
from ws.sources import outlook_com

ITEM = Item(id="git:vigilix:portal:3f2a9c1", kind="commit", start="2026-12-08T10:00:00+00:00", end=None, client="vigilix",
            source="git", title="Add login")


def make_run(tmp_path, report, mode="client", name="vigilix", levels=None, timesheet=None, items=None, states=None):
    run = tmp_path / "run"
    run.mkdir()
    write_items(run / "report-items.jsonl", [ITEM] if items is None else items)
    selection = {"mode": mode, "name": name, "levels": levels or {"vigilix": "full"}, "counts": {},
                 "unassigned": 0, "dropped_other_clients": 0, "duplicate_ids": []}
    (run / "selection.json").write_text(json.dumps(selection), encoding="utf-8")
    if states is None:
        states = [{"source": "git", "client": "vigilix", "target": "", "status": "ok", "count": 1, "reason": None}]
    (run / "sources.json").write_text(json.dumps(states), encoding="utf-8")
    if timesheet is not None:
        (run / "timesheet.json").write_text(json.dumps(timesheet), encoding="utf-8")
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return run, path


def good_report(items=("git:vigilix:portal:3f2a9c1",), type="report", sections=None):
    sections = {"highlights": [{"text": "Shipped login — إطلاق", "items": list(items), "tag": None, "link": None}]} \
        if sections is None else sections
    return {"version": 1, "type": type, "language": "English",
            "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "Week of Dec 7, 2026"},
            "clients": [{"client": "vigilix", "level": "full", "hours_total": 3.0, "sections": sections}]}


def classic_mailbox(name, address):
    return {"name": name, "address": address, "backend": "outlook-desktop"}


def save_draft_config(audience_mailbox=None, two_clients=False):
    cfg = wsconfig.default_config()
    cfg["clients"]["vigilix"] = {"mailboxes": [classic_mailbox("vigilix-mail", "ahmed@vigilix.com")]}
    if two_clients:
        cfg["clients"]["flairstech"] = {"mailboxes": [classic_mailbox("flairstech-mail", "ahmed@flairstech.com")]}
    cfg["audiences"]["team"] = {"clients": {"vigilix": "full", **({"flairstech": "full"} if two_clients else {})},
                                "draft_mailbox": audience_mailbox}
    wsconfig.save_config(cfg)


def rendered_html(run_script, run, report_path, tmp_path) -> Path:
    out = tmp_path / "html-out"
    result = run_script("render.py", "file", "--run", run, "--report", report_path, "--out", out / "r.html")
    assert result.returncode == 0, result.stderr
    (written,) = out.iterdir()
    return written


def draft_args(run, report_path, html, *extra):
    return ["draft", "--run", str(run), "--report", str(report_path), "--html", str(html), *extra]


def run_draft(capsys, *args):
    import render
    from ws.cli import run_main

    code = run_main(render.main, list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def fake_outlook(monkeypatch, address="ahmed@vigilix.com"):
    from fakeoutlook import FakeStore, account, use

    store = FakeStore()
    use(monkeypatch, account(address, store))
    return store


def no_com_call(monkeypatch):
    def refuse():
        raise AssertionError("Outlook must not be opened")

    monkeypatch.setattr(outlook_com, "open_namespace", refuse)
