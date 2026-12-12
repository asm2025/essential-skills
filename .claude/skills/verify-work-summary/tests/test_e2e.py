"""End to end: two clients, two audiences, one run folder, driven only through the scripts."""

import json
from pathlib import Path

from openpyxl import load_workbook

from test_git import commit, init
from ws import config as wsconfig
from ws.items import Item, read_items, write_items

OWN_VIGILIX = "ahmed.assem@vigilix.com"
OWN_FLAIRS = "ahmed@flairstech.com"
OUTSIDER = "someone.else@example.com"

VTT = (
    "WEBVTT\n\n"
    "00:00:01.000 --> 00:00:04.000\n<v Alice Smith>Welcome to the flairstech planning call.</v>\n\n"
    "00:00:05.000 --> 00:40:00.000\n<v Ahmed>Here is the plan.</v>\n"
)


def build_config(vig, flx, transcripts):
    cfg = wsconfig.default_config()
    cfg["me"] = {"name": "Ahmed"}
    cfg["clients"]["vigilix"] = {
        "domains": ["vigilix.com"], "timezone": "America/Toronto",
        "work_week": ["mon", "tue", "wed", "thu", "fri"],
        "author_emails": [OWN_VIGILIX], "repos": [{"name": "portal", "path": str(vig)}],
    }
    cfg["clients"]["flairstech"] = {
        "domains": ["flairstech.com"], "timezone": "America/Toronto",
        "work_week": ["mon", "tue", "wed", "thu", "fri"],
        "author_emails": [OWN_FLAIRS], "repos": [{"name": "site", "path": str(flx)}],
        "transcript_folders": [str(transcripts)],
    }
    cfg["audiences"]["vigilix-manager"] = {"clients": {"vigilix": "full"}}
    cfg["audiences"]["flairstech-manager"] = {"clients": {"flairstech": "full", "vigilix": "summary"}}
    wsconfig.fill_defaults(cfg)
    wsconfig.save_config(cfg)


def meeting(id, title, people, day, hour):
    return Item(
        id=id, source="fathom", kind="meeting", title=title, people=people,
        start=f"2026-12-{day:02d}T{hour:02d}:00:00-05:00", end=f"2026-12-{day:02d}T{hour:02d}:45:00-05:00",
    )


def ok(result):
    assert result.returncode == 0, f"exit {result.returncode}\nstdout: {result.stdout}\nstderr: {result.stderr}"
    return result


def report_file(path, clients, type="report"):
    report = {
        "version": 1, "type": type,
        "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "Dec 7 - Dec 11, 2026"},
        "clients": clients,
    }
    Path(path).write_text(json.dumps(report), encoding="utf-8")
    return path


def test_two_clients_weekly(tmp_path, run_script):
    # 1. Two repos with commits by the owner's two addresses (and one outsider) across the week.
    vig = init(tmp_path / "vig")
    commit(vig, "Vigilix login fix PMNV-1", when="2026-12-08T15:00:00+00:00", email=OWN_VIGILIX)
    commit(vig, "Vigilix follow-up", when="2026-12-09T15:00:00+00:00", email=OWN_VIGILIX)
    commit(vig, "Not the owner", when="2026-12-09T16:00:00+00:00", email=OUTSIDER)
    flx = init(tmp_path / "flx")
    commit(flx, "Flairs landing page", when="2026-12-09T14:00:00+00:00", email=OWN_FLAIRS)
    commit(flx, "Flairs footer", when="2026-12-10T14:30:00+00:00", email=OWN_FLAIRS)
    commit(flx, "Flairs repo, vigilix address", when="2026-12-10T15:00:00+00:00", email=OWN_VIGILIX)

    # 2. A transcript folder for flairstech.
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    (transcripts / "2026-12-10 1000 Flairs planning.vtt").write_text(VTT, encoding="utf-8")

    # 3. Clients and audiences.
    build_config(vig, flx, transcripts)

    # 4. Collect the local sources.
    collected = ok(run_script("collect.py", "run", "--from", "2026-12-07", "--to", "2026-12-11",
                              "--sources", "git,transcripts"))
    first = collected.stdout.splitlines()[0]
    assert first.startswith("RUN=")
    run = Path(first[4:])
    assert run.is_dir()
    assert "ok git vigilix portal 2 items" in collected.stdout.splitlines()
    assert "ok git flairstech site 2 items" in collected.stdout.splitlines()
    assert (run / "items-transcripts.jsonl").exists()

    # 5. Connector items: a vigilix-only meeting, a two-domain meeting, a meeting with no known domain.
    write_items(run / "items-connector-fathom.jsonl", [
        meeting("fathom:v1", "Vigilix secret roadmap", ["bob@vigilix.com"], 8, 11),
        meeting("fathom:b1", "Joint planning", ["bob@vigilix.com", "carol@flairstech.com"], 9, 11),
        meeting("fathom:n1", "Unknown vendor call", ["dave@example.com"], 10, 11),
    ])
    ok(run_script("assign.py", "--run", run, "--audience", "flairstech-manager"))
    selection = json.loads((run / "selection.json").read_text(encoding="utf-8"))
    assert selection["mode"] == "audience"
    assert selection["levels"] == {"flairstech": "full", "vigilix": "summary"}
    assert selection["unassigned"] == 2
    assert selection["dropped_other_clients"] == 0

    report_items = read_items(run / "report-items.jsonl")
    by_client = {}
    for item in report_items:
        by_client.setdefault(item.client, []).append(item)
    assert set(by_client) == {"flairstech", "vigilix"}
    assert "fathom:v1" not in {i.id for i in report_items}  # a summary client has no meeting detail
    assert {i.kind for i in by_client["vigilix"]} == {"commit"}
    flairs_commit = next(i for i in by_client["flairstech"] if i.kind == "commit")
    flairs_transcript = next(i for i in by_client["flairstech"] if i.kind == "transcript")
    vigilix_commit = by_client["vigilix"][0]

    # 6. A report that cites only allowed ids renders in chat.
    good = report_file(tmp_path / "report.json", [
        {"client": "flairstech", "level": "full", "hours_total": None, "sections": {
            "highlights": [{"text": "Landing page and footer shipped.", "items": [flairs_commit.id]}],
            "meetings": [{"text": "Planning call held.", "items": [flairs_transcript.id]}],
        }},
        {"client": "vigilix", "level": "summary", "hours_total": None, "sections": {
            "progress": [{"text": "Login fix done.", "items": [vigilix_commit.id]}],
        }},
    ])
    chat = ok(run_script("render.py", "chat", "--run", run, "--report", good))
    assert "Landing page and footer shipped." in chat.stdout
    assert "Login fix done." in chat.stdout
    assert "Vigilix secret roadmap" not in chat.stdout

    # 7. A report that cites the vigilix meeting fails validation.
    bad = report_file(tmp_path / "bad.json", [
        {"client": "flairstech", "level": "full", "hours_total": None, "sections": {}},
        {"client": "vigilix", "level": "summary", "hours_total": None, "sections": {
            "progress": [{"text": "Roadmap discussed.", "items": ["fathom:v1"]}],
        }},
    ])
    refused = run_script("render.py", "chat", "--run", run, "--report", bad)
    assert refused.returncode == 1
    assert "fathom:v1" in refused.stderr
    assert refused.stdout == ""

    # 8. The timesheet: estimate, confirm, then an .xlsx.
    estimate = ok(run_script("timesheet.py", "estimate", "--run", run))
    assert "flairstech" in estimate.stdout and "vigilix" in estimate.stdout
    ok(run_script("timesheet.py", "confirm", "--run", run))
    rows = json.loads((run / "timesheet.json").read_text(encoding="utf-8"))
    assert {r["client"] for r in rows} == {"flairstech", "vigilix"}
    assert all(r["final_hours"] is not None for r in rows)
    sheet_report = report_file(tmp_path / "ts-report.json", [
        {"client": "flairstech", "level": "full", "sections": {}},
        {"client": "vigilix", "level": "summary", "sections": {}},
    ], type="timesheet")
    out = tmp_path / "out" / "ts.xlsx"
    written = ok(run_script("render.py", "file", "--run", run, "--report", sheet_report, "--out", out))
    assert written.stdout.startswith("OK: wrote ")
    (xlsx,) = (tmp_path / "out").glob("*-ts.xlsx")
    workbook = load_workbook(xlsx)
    assert set(workbook.sheetnames) == {"flairstech", "vigilix"}
    texts = [str(cell.value) for sheet in workbook for row in sheet.iter_rows() for cell in row if cell.value is not None]
    assert "Total" in texts  # the summary client collapses to a Total row per day
    assert not any("Vigilix secret roadmap" in t or "Vigilix login fix" in t for t in texts)

    # 9. The vigilix manager's view holds nothing of flairstech.
    ok(run_script("assign.py", "--run", run, "--audience", "vigilix-manager"))
    for name in ("report-items.jsonl", "hours-items.jsonl"):
        items = read_items(run / name)
        assert items, name
        assert {i.client for i in items} == {"vigilix"}, name
    selection = json.loads((run / "selection.json").read_text(encoding="utf-8"))
    assert selection["levels"] == {"vigilix": "full"}
    assert selection["unassigned"] == 2
    assert selection["dropped_other_clients"] >= 1
    assert "fathom:v1" in {i.id for i in read_items(run / "report-items.jsonl")}

    # 10. Clean up.
    ok(run_script("collect.py", "cleanup", "--run", run))
    assert not run.exists()
