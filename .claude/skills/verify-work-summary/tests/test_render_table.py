import csv
import io
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest

from ws import config as wsconfig
from ws import render_table as rt
from ws.cli import RuntimeFailure
from ws.entries import entry_sources
from ws.items import Item, write_items


def item(item_id, start, client="woodgrove", source="git", link=None, sources=None):
    return Item(id=item_id, kind="commit", start=start, end=None, client=client, source=source, title="t",
                link=link, sources=sources or [])


ITEMS = {i.id: i for i in [
    item("a", "2026-12-09T10:00:00+00:00", link="https://x/a"),
    item("b", "2026-12-08T09:00:00+00:00", source="outlook-desktop", sources=["outlook-desktop", "graph"],
         link="https://x/b"),
    item("c", "2026-12-10T09:00:00+00:00", client="fabrikam", link="https://x/c"),
    item("d", "2026-12-10T09:30:00+00:00", client=None, source="graph"),
]}


def entry(text, items=(), link=None, tag=None):
    return {"text": text, "items": list(items), "link": link, "tag": tag}


def report(clients, unassigned=None, type="report"):
    data = {"version": 1, "type": type, "period": {"start": "2026-12-07", "end": "2026-12-11", "label": "W"},
            "clients": clients}
    if unassigned is not None:
        data["unassigned"] = unassigned
    return data


def client(name, sections=None, level="full", hours_total=None):
    return {"client": name, "level": level, "hours_total": hours_total, "sections": sections or {}}


# ------------------------------------------------------------------------------------------ report rows

def test_merged_meeting_source_column_shows_names():
    merged = item("m", "2026-12-08T09:00:00+00:00", source="outlook-desktop",
                  sources=["outlook-desktop:00000000ABCDEF", "fathom:123", "outlook-desktop:00000000FFFF"])
    assert entry_sources({"items": ["m"]}, {"m": merged}) == ["outlook-desktop", "fathom"]


def test_report_rows_columns_and_dates():
    rep = report([
        client("woodgrove", {
            "highlights": [entry("Shipped login", ["a", "b"], link="https://entry"), entry("No items")],
            "progress": [entry("Fixed a bug", ["b"])],
        }),
        client("fabrikam", {"highlights": [entry("Did c", ["c"])]}),
    ])
    sheets = rt.report_rows(rep, ITEMS)
    assert list(sheets) == ["woodgrove", "fabrikam"]
    assert sheets["woodgrove"] == [
        ["2026-12-08", "woodgrove", "highlights", "Shipped login", "git, outlook-desktop, graph", "https://entry"],
        ["2026-12-07", "woodgrove", "highlights", "No items", "", ""],
        ["2026-12-08", "woodgrove", "progress", "Fixed a bug", "outlook-desktop, graph", "https://x/b"],
    ]
    assert sheets["fabrikam"][0][5] == "https://x/c"


def test_report_rows_combined_adds_summary_and_unassigned():
    rep = report([client("woodgrove", {"highlights": [entry("V", ["a"])]}),
                  client("fabrikam", {"highlights": [entry("F", ["c"])]})],
                 unassigned=[entry("Orphan", ["d"])])
    sheets = rt.report_rows(rep, ITEMS, combined=True)
    assert list(sheets) == ["Summary", "woodgrove", "fabrikam", "Unassigned"]
    assert [row[3] for row in sheets["Summary"]] == ["V", "F", "Orphan"]
    assert sheets["Unassigned"][0][:4] == ["2026-12-10", "unassigned", "", "Orphan"]
    flat = rt.flat_rows(sheets)
    assert [row[3] for row in flat] == ["V", "F", "Orphan"]


def test_report_rows_without_combined_has_no_summary():
    rep = report([client("woodgrove", {"highlights": [entry("V", ["a"])]})])
    assert "Summary" not in rt.report_rows(rep, ITEMS)


def test_report_rows_hours_client_gets_an_hours_row_and_empty_client_a_sheet():
    rep = report([client("woodgrove", level="hours", hours_total=12.5), client("fabrikam")])
    sheets = rt.report_rows(rep, ITEMS)
    assert sheets["woodgrove"] == [["2026-12-07", "woodgrove", "hours", "12.5", "", ""]]
    assert sheets["fabrikam"] == []


def test_sheet_names_are_sanitized_and_unique():
    assert rt.sheet_name("a[b]c:d*e?f/g\\h") == "a_b_c_d_e_f_g_h"
    assert len(rt.sheet_name("x" * 50)) == 31
    rep = report([client("summary"), client("x" * 40), client("X" * 40)])
    names = list(rt.report_rows(rep, ITEMS, combined=True))
    assert names[0] == "Summary" and len({n.lower() for n in names}) == len(names)
    assert all(len(n) <= 31 for n in names)


# ------------------------------------------------------------------------------------------ timesheet rows

ROWS = [
    {"date": "2026-12-07", "client": "woodgrove", "project": "Portal", "task": "Login", "proposed_hours": 2,
     "final_hours": 2.5, "basis": "meeting 45m"},
    {"date": "2026-12-08", "client": "woodgrove", "project": "Portal", "task": "Fix", "proposed_hours": 1,
     "final_hours": 1.25, "basis": "commits"},
    {"date": "2026-12-08", "client": "fabrikam", "project": "", "task": "Total", "proposed_hours": 3,
     "final_hours": 3, "basis": ""},
]


def test_timesheet_rows_columns_and_totals():
    sheets = rt.timesheet_rows(ROWS, totals=True)
    assert list(sheets) == ["woodgrove", "fabrikam"]
    assert sheets["woodgrove"][0] == ["2026-12-07", "woodgrove", "Portal", "Login", 2, "meeting 45m", 2.5]
    assert sheets["woodgrove"][-1] == ["Total", "woodgrove", "", "", 3, "", 3.75]
    assert sheets["fabrikam"][-1] == ["Total", "fabrikam", "", "", 3, "", 3]
    flat = rt.timesheet_rows(ROWS, totals=False)
    assert all(row[0] != "Total" for rows in flat.values() for row in rows)


def test_timesheet_rows_combined_summary():
    sheets = rt.timesheet_rows(ROWS, totals=True, combined=True)
    assert list(sheets)[0] == "Summary"
    assert len(sheets["Summary"]) == 4 and sheets["Summary"][-1][0] == "Total"
    assert sheets["Summary"][-1][6] == 6.75
    assert len(rt.flat_rows(rt.timesheet_rows(ROWS, totals=False, combined=True))) == 3


def test_xlsx_sheets_and_totals(tmp_path):
    path = tmp_path / "ts.xlsx"
    sheets = {name: (rt.TIMESHEET_HEADERS, rows) for name, rows in rt.timesheet_rows(ROWS, totals=True).items()}
    rt.write_xlsx(path, sheets, append=False)
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["woodgrove", "fabrikam"]
    ws = wb["woodgrove"]
    assert [c.value for c in ws[1]] == rt.TIMESHEET_HEADERS
    assert [c.value for c in ws[ws.max_row]][0] == "Total"
    assert ws.cell(ws.max_row, 7).value == sum(r["final_hours"] for r in ROWS if r["client"] == "woodgrove")
    assert isinstance(ws.cell(2, 7).value, float)


def test_xlsx_text_starting_with_equals_stays_text(tmp_path):
    path = tmp_path / "x.xlsx"
    rt.write_xlsx(path, {"s": (["a"], [["=1+1"], ["\x07bell"]])}, append=False)
    ws = openpyxl.load_workbook(path)["s"]
    assert ws["A2"].value == "=1+1" and ws["A2"].data_type == "s"
    assert ws["A3"].value == "bell"


# ------------------------------------------------------------------------------------------ csv

def test_csv_timesheet_no_totals(tmp_path):
    path = tmp_path / "ts.csv"
    flat = rt.flat_rows(rt.timesheet_rows(ROWS, totals=False))
    rt.write_csv(path, rt.TIMESHEET_HEADERS, flat, append=False)
    text = path.read_text(encoding="utf-8-sig")
    assert "Total,woodgrove" not in text and not any(line.startswith("Total") for line in text.splitlines())
    parsed = list(csv.reader(io.StringIO(text)))
    assert parsed[0] == rt.TIMESHEET_HEADERS and len(parsed) == 4


def test_csv_bom_and_arabic(tmp_path):
    path = tmp_path / "r.csv"
    rt.write_csv(path, rt.FLAT_HEADERS, [["2026-12-07", "woodgrove", "highlights", "مرحبا", "git", ""]], append=False)
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and not raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")
    assert list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))[1][3] == "مرحبا"


def test_append_csv_adds_rows_without_second_bom(tmp_path):
    path = tmp_path / "r.csv"
    rt.write_csv(path, rt.FLAT_HEADERS, [["d1", "c", "s", "one", "git", ""]], append=False)
    rt.write_csv(path, rt.FLAT_HEADERS, [["d2", "c", "s", "two", "git", ""]], append=True)
    raw = path.read_bytes()
    assert raw.count(b"\xef\xbb\xbf") == 1
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert [r[3] for r in rows] == ["item", "one", "two"]


def test_append_csv_terminates_an_unterminated_last_line_and_keeps_a_bomless_file(tmp_path):
    path = tmp_path / "r.csv"
    path.write_bytes(",".join(rt.FLAT_HEADERS).encode() + b"\r\nx,y,z,w,v,u")
    rt.write_csv(path, rt.FLAT_HEADERS, [["d2", "c", "s", "two", "git", ""]], append=True)
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert [r[0] for r in csv.reader(io.StringIO(raw.decode("utf-8")))] == ["date", "x", "d2"]


def test_append_csv_to_an_empty_file_writes_the_header_and_bom(tmp_path):
    path = tmp_path / "r.csv"
    path.write_bytes(b"")
    rt.write_csv(path, rt.FLAT_HEADERS, [["d", "c", "s", "i", "g", ""]], append=True)
    assert path.read_bytes().startswith(b"\xef\xbb\xbfdate,")


def test_append_csv_header_mismatch(tmp_path):
    path = tmp_path / "r.csv"
    rt.write_csv(path, rt.FLAT_HEADERS, [["d", "c", "s", "i", "g", ""]], append=False)
    before = path.read_bytes()
    with pytest.raises(RuntimeFailure, match="header differs"):
        rt.write_csv(path, rt.TIMESHEET_HEADERS, [["x"] * 7], append=True)
    assert path.read_bytes() == before


# ------------------------------------------------------------------------------------------ xlsx append

def build_recap(path, header_row=4, data_rows=5):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Weekly Recap"
    ws["A1"] = "Title above the table"
    for col, name in enumerate(["Week", "Person", "Notes"], 1):
        ws.cell(header_row, col, name)
    for i in range(data_rows):
        ws.cell(header_row + 1 + i, 1, f"w{i}")
        ws.cell(header_row + 1 + i, 3, f"n{i}")
    ws.cell(header_row + data_rows + 3, 2, None)  # blank rows below do not count
    wb.save(path)


def test_append_xlsx_under_header_row(tmp_path):
    path = tmp_path / "recap.xlsx"
    build_recap(path)
    before = [[c.value for c in row] for row in openpyxl.load_workbook(path)["Weekly Recap"].iter_rows(max_row=9)]
    rt.write_xlsx(path, {"Weekly Recap": (["Notes", "Week"], [["fresh", "w9"]])}, append=True, header_row=4)
    ws = openpyxl.load_workbook(path)["Weekly Recap"]
    assert [[c.value for c in row] for row in ws.iter_rows(max_row=9)] == before
    assert [c.value for c in ws[10]][:3] == ["w9", None, "fresh"]
    assert ws.max_row == 10


def test_append_xlsx_missing_column_is_an_error_and_changes_nothing(tmp_path):
    path = tmp_path / "recap.xlsx"
    build_recap(path)
    before = path.read_bytes()
    with pytest.raises(RuntimeFailure, match="Missing"):
        rt.write_xlsx(path, {"Weekly Recap": (["Missing"], [["x"]])}, append=True, header_row=4)
    assert path.read_bytes() == before


def test_append_creates_missing_sheet(tmp_path):
    path = tmp_path / "recap.xlsx"
    build_recap(path)
    rt.write_xlsx(path, {"fabrikam": (rt.FLAT_HEADERS, [["d", "fabrikam", "s", "i", "g", ""]])}, append=True)
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["Weekly Recap", "fabrikam"]
    assert [c.value for c in wb["fabrikam"][1]] == rt.FLAT_HEADERS
    assert wb["fabrikam"]["B2"].value == "fabrikam"


def test_new_workbook_with_a_header_row_leaves_rows_above_empty(tmp_path):
    path = tmp_path / "n.xlsx"
    rt.write_xlsx(path, {"S": (["a", "b"], [["1", "2"]])}, append=False, header_row=3)
    ws = openpyxl.load_workbook(path)["S"]
    assert [c.value for c in ws[3]] == ["a", "b"] and ws["A4"].value == "1" and ws["A1"].value is None


# ------------------------------------------------------------------------------------------ csv formulas

def read_csv(path):
    return list(csv.reader(io.StringIO(Path(path).read_bytes().decode("utf-8-sig"), newline="")))


def test_csv_formula_cells_are_neutralized(tmp_path):
    path = tmp_path / "f.csv"
    cells = ["=cmd|' /C calc'!A0", "+1", "@x", "-1+2", "\tsneaky", "\rcr", "plain", "a=b"]
    rt.write_csv(path, ["h"] * len(cells), [cells], append=False)
    assert read_csv(path)[1] == ["'=cmd|' /C calc'!A0", "'+1", "'@x", "'-1+2", "'\tsneaky", "'\rcr", "plain", "a=b"]


def test_csv_bullet_lines_become_bullets_and_a_negative_number_stays_numeric(tmp_path):
    path = tmp_path / "f.csv"
    rt.write_csv(path, ["h1", "h2", "h3"], [["- a\n- b", -1.5, -2], ["intro\n- c", "- one", "x - y"]], append=False)
    rows = read_csv(path)
    assert rows[1] == ["\u2022 a\n\u2022 b", "-1.5", "-2"]
    assert rows[2] == ["intro\n\u2022 c", "\u2022 one", "x - y"]


def test_csv_headers_are_neutralized_and_append_matches_them(tmp_path):
    path = tmp_path / "f.csv"
    rt.write_csv(path, ["=bad", "ok"], [["1", "2"]], append=False)
    assert read_csv(path)[0] == ["'=bad", "ok"]
    rt.write_csv(path, ["=bad", "ok"], [["=evil", "-1+1"]], append=True)
    assert read_csv(path)[2] == ["'=evil", "'-1+1"]
    with pytest.raises(RuntimeFailure, match="header differs"):
        rt.write_csv(path, ["other", "ok"], [["1", "2"]], append=True)


# ------------------------------------------------------------------------------------------ dates, sheets

def test_entry_date_uses_the_client_zone_and_compares_real_instants():
    from zoneinfo import ZoneInfo
    items = {i.id: i for i in [
        item("late", "2026-12-08T23:30:00+00:00"),
        item("offset", "2026-12-09T00:30:00+02:00"),   # 22:30 UTC on the 8th, earlier than "late"
    ]}
    rep = report([client("woodgrove", {"highlights": [entry("E", ["late", "offset"])]})])
    plain = rt.report_rows(rep, items)["woodgrove"][0][0]
    assert plain == "2026-12-09"   # the earliest instant, as written in its own offset
    cairo = rt.report_rows(rep, items, zones={"woodgrove": ZoneInfo("Africa/Cairo")})["woodgrove"][0][0]
    assert cairo == "2026-12-09"
    toronto = rt.report_rows(rep, items, zones={"woodgrove": ZoneInfo("America/Toronto")})["woodgrove"][0][0]
    assert toronto == "2026-12-08"
    only_late = report([client("woodgrove", {"highlights": [entry("E", ["late"])]})])
    assert rt.report_rows(only_late, items, zones={"woodgrove": ZoneInfo("Africa/Cairo")})["woodgrove"][0][0] == "2026-12-09"
    assert rt.report_rows(only_late, items)["woodgrove"][0][0] == "2026-12-08"


def test_append_finds_a_sanitized_sheet_again(tmp_path):
    path = tmp_path / "s.xlsx"
    rt.write_xlsx(path, {"a/b": (["h"], [["1"]])}, append=False)
    assert openpyxl.load_workbook(path).sheetnames == ["a_b"]
    rt.write_xlsx(path, {"a/b": (["h"], [["2"]])}, append=True)
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["a_b"] and [c.value for c in wb["a_b"]["A"]] == ["h", "1", "2"]


def test_check_append_reports_a_missing_column_without_writing(tmp_path):
    path = tmp_path / "recap.xlsx"
    build_recap(path)
    before = path.read_bytes()
    with pytest.raises(RuntimeFailure, match="Missing"):
        rt.check_append(path, {"Weekly Recap": (["Missing"], [])}, header_row=4)
    rt.check_append(path, {"Weekly Recap": (["Notes"], []), "new sheet": (["anything"], [])}, header_row=4)
    assert path.read_bytes() == before


# ------------------------------------------------------------------------------------------ backup, risk

def test_backup_made(tmp_path):
    path = tmp_path / "recap.xlsx"
    build_recap(path)
    now = datetime(2026, 12, 12, 14, 30, 5)
    bak = rt.backup(path, now)
    assert bak.name == "recap.bak-20261212143005.xlsx" and bak.parent == path.parent
    assert bak.read_bytes() == path.read_bytes()
    again = rt.backup(path, now)
    assert again != bak and again.read_bytes() == bak.read_bytes()


def test_risky_features_detected(tmp_path):
    from openpyxl.chart import BarChart, Reference
    path = tmp_path / "chart.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    for i in range(1, 4):
        ws.append([i, i * 2])
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=3))
    ws.add_chart(chart, "D2")
    wb.save(path)
    found = rt.risky_features(path)
    assert "charts" in found and "drawings" in found
    plain = tmp_path / "plain.xlsx"
    build_recap(plain)
    assert rt.risky_features(plain) == []


def test_risky_features_reports_tables(tmp_path):
    from openpyxl.worksheet.table import Table
    path = tmp_path / "tbl.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["a", "b"])
    ws.append([1, 2])
    ws.add_table(Table(displayName="T1", ref="A1:B2"))
    wb.save(path)
    assert rt.risky_features(path) == ["tables"]


def test_backup_permission_error_uses_the_locked_wording(tmp_path, monkeypatch):
    path = tmp_path / "recap.xlsx"
    build_recap(path)

    def denied(src, dst):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(rt.shutil, "copyfile", denied)
    with pytest.raises(RuntimeFailure, match="is open in another program or read-only"):
        rt.backup(path, datetime(2026, 12, 12, 14, 30, 5))


# ------------------------------------------------------------------------------------------ locked files

def leftovers(folder, keep):
    return sorted(p.name for p in folder.iterdir() if p.name != keep and ".bak-" not in p.name)


needs_non_root = pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                                    reason="root can write to a read-only file")


@needs_non_root
def test_locked_file(tmp_path):
    path = tmp_path / "recap.xlsx"
    build_recap(path)
    original = path.read_bytes()
    os.chmod(path, stat.S_IREAD)
    try:
        with pytest.raises(RuntimeFailure, match="is open in another program or read-only"):
            rt.write_xlsx(path, {"S": (["a"], [["1"]])}, append=False)
        with pytest.raises(RuntimeFailure, match="is open in another program or read-only"):
            rt.write_xlsx(path, {"Weekly Recap": (["Week"], [["1"]])}, append=True, header_row=4)
        with pytest.raises(RuntimeFailure, match="is open in another program or read-only"):
            rt.write_csv(path, ["a"], [["1"]], append=False)
    finally:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    assert path.read_bytes() == original
    assert leftovers(tmp_path, "recap.xlsx") == []


def test_permission_error_on_replace(tmp_path, monkeypatch):
    path = tmp_path / "recap.xlsx"
    build_recap(path)
    original = path.read_bytes()

    def locked(src, dst):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(RuntimeFailure, match="is open in another program or read-only"):
        rt.write_xlsx(path, {"Weekly Recap": (["Week"], [["1"]])}, append=True, header_row=4)
    assert path.read_bytes() == original
    assert leftovers(tmp_path, "recap.xlsx") == []


# ------------------------------------------------------------------------------------------ render.py file

ITEM = Item(id="git:woodgrove:portal:3f2a9c1", kind="commit", start="2026-12-08T10:00:00+00:00", end=None, client="woodgrove",
            source="git", title="Add login", link="https://example.test/c/1")
FLAIR = Item(id="git:fabrikam:flair:1", kind="commit", start="2026-12-09T10:00:00+00:00", end=None, client="fabrikam",
             source="git", title="Flair")


def make_run(tmp_path, rep, mode="client", name="woodgrove", levels=None, timesheet=None, items=None):
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    write_items(run / "report-items.jsonl", [ITEM] if items is None else items)
    selection = {"mode": mode, "name": name, "levels": levels or {"woodgrove": "full"}, "counts": {},
                 "unassigned": 0, "dropped_other_clients": 0, "duplicate_ids": []}
    (run / "selection.json").write_text(json.dumps(selection), encoding="utf-8")
    (run / "sources.json").write_text("[]", encoding="utf-8")
    if timesheet is not None:
        (run / "timesheet.json").write_text(json.dumps(timesheet), encoding="utf-8")
    path = tmp_path / "report.json"
    path.write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    return run, path


def good_report(type="report", sections=None):
    sections = {"highlights": [entry("Shipped login — إطلاق", [ITEM.id])]} if sections is None else sections
    return report([client("woodgrove", sections, hours_total=3.0)], type=type)


def ts_row(client_name, date, task, final, project="Portal", basis="meeting 45m"):
    return {"date": date, "client": client_name, "project": project, "task": task, "task_key": "",
            "proposed_hours": final, "final_hours": final, "basis": basis, "items": [], "confirmed_at": "x"}


def test_cli_report_xlsx_sheets_and_timestamped_name(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    out = tmp_path / "out" / "r.xlsx"
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", out)
    assert result.returncode == 0, result.stderr
    (written,) = (tmp_path / "out").iterdir()
    assert re.fullmatch(r"\d{14}-r\.xlsx", written.name)
    ws = openpyxl.load_workbook(written)["woodgrove"]
    assert [c.value for c in ws[1]] == rt.FLAT_HEADERS
    assert [c.value for c in ws[2]] == ["2026-12-08", "woodgrove", "highlights", "Shipped login — إطلاق", "git",
                                         "https://example.test/c/1"]


def test_cli_combined_report_csv_is_one_flat_file(tmp_path, run_script):
    rep = report([client("woodgrove", {"highlights": [entry("V", [ITEM.id])]}),
                  client("fabrikam", {"highlights": [entry("F", [FLAIR.id])]})])
    run, path = make_run(tmp_path, rep, mode="combined", name=None,
                         levels={"woodgrove": "full", "fabrikam": "full"}, items=[ITEM, FLAIR])
    out = tmp_path / "r.csv"
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", out)
    assert result.returncode == 0, result.stderr
    (written,) = tmp_path.glob("*-r.csv")
    rows = list(csv.reader(io.StringIO(written.read_bytes().decode("utf-8-sig"))))
    assert rows[0] == rt.FLAT_HEADERS and [r[1] for r in rows[1:]] == ["woodgrove", "fabrikam"]


def test_cli_timesheet_xlsx_summary_level_collapses_rows(tmp_path, run_script):
    rows = [ts_row("woodgrove", "2026-12-07", "Login", 2.0), ts_row("woodgrove", "2026-12-07", "Fix", 1.0),
            ts_row("fabrikam", "2026-12-07", "Secret meeting title", 4.0, basis="meeting Acquisition plan")]
    rep = report([client("woodgrove"), client("fabrikam", level="summary")], type="timesheet")
    run, path = make_run(tmp_path, rep, mode="combined", name=None,
                         levels={"woodgrove": "full", "fabrikam": "summary"}, timesheet=rows, items=[ITEM, FLAIR])
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "ts.xlsx")
    assert result.returncode == 0, result.stderr
    (written,) = tmp_path.glob("*-ts.xlsx")
    wb = openpyxl.load_workbook(written)
    assert wb.sheetnames == ["Summary", "woodgrove", "fabrikam"]
    flair = [[c.value for c in row] for row in wb["fabrikam"].iter_rows()]
    assert flair[1] == ["2026-12-07", "fabrikam", None, "Total", 4.0, None, 4.0]
    assert flair[2][0] == "Total" and flair[2][6] == 4.0
    assert "Secret" not in json.dumps(flair) and "Acquisition" not in json.dumps(flair)
    assert wb["Summary"].cell(wb["Summary"].max_row, 7).value == 7.0


def test_cli_append_timesheet_xlsx_adds_no_totals_row(tmp_path, run_script):
    rows = [ts_row("woodgrove", "2026-12-07", "Login", 2.0)]
    run, path = make_run(tmp_path, good_report(type="timesheet", sections={}), timesheet=rows)
    target = tmp_path / "ts.xlsx"
    first = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--overwrite")
    assert first.returncode == 0, first.stderr
    again = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--append")
    assert again.returncode == 0, again.stderr
    sheet = [[c.value for c in row] for row in openpyxl.load_workbook(target)["woodgrove"].iter_rows()]
    assert [r[0] for r in sheet if r[0] == "Total"] == ["Total"]
    assert [r[3] for r in sheet[1:]].count("Login") == 2


def test_cli_timesheet_csv_has_no_total_row(tmp_path, run_script):
    rows = [ts_row("woodgrove", "2026-12-07", "Login", 2.0)]
    run, path = make_run(tmp_path, good_report(type="timesheet", sections={}), timesheet=rows)
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "ts.csv")
    assert result.returncode == 0, result.stderr
    (written,) = tmp_path.glob("*-ts.csv")
    parsed = list(csv.reader(io.StringIO(written.read_bytes().decode("utf-8-sig"))))
    assert parsed[0] == rt.TIMESHEET_HEADERS and len(parsed) == 2


def test_cli_append_csv_keeps_one_bom(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    target = tmp_path / "all.csv"
    first = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--overwrite")
    assert first.returncode == 0, first.stderr
    again = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--append")
    assert again.returncode == 0, again.stderr
    raw = target.read_bytes()
    assert raw.count(b"\xef\xbb\xbf") == 1
    assert len(list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))) == 3


def test_cli_append_xlsx_backs_up_and_warns_about_charts(tmp_path, run_script):
    from openpyxl.chart import BarChart, Reference
    target = tmp_path / "book.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "woodgrove"
    ws.append(rt.FLAT_HEADERS)
    ws.append(["d", "woodgrove", "s", "old", "git", ""])
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=1, min_row=1, max_row=2))
    ws.add_chart(chart, "J2")
    wb.save(target)
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--append")
    assert result.returncode == 0, result.stderr
    (bak,) = tmp_path.glob("book.bak-*.xlsx")
    assert re.search(r"WARNING: .*book\.xlsx has charts.*Backup: .*book\.bak-\d{14}\.xlsx", result.stderr)
    assert result.stdout.strip() == f"OK: wrote {target}"
    ws = openpyxl.load_workbook(target)["woodgrove"]
    assert [c.value for c in ws[3]][3] == "Shipped login — إطلاق" and ws["D2"].value == "old"
    assert openpyxl.load_workbook(bak)["woodgrove"].max_row == 2


def test_cli_overwrite_xlsx_replaces_after_backup(tmp_path, run_script):
    target = tmp_path / "book.xlsx"
    rt.write_xlsx(target, {"old": (["a"], [["1"]])}, append=False)
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--overwrite")
    assert result.returncode == 0, result.stderr
    assert openpyxl.load_workbook(target).sheetnames == ["woodgrove"]
    (bak,) = tmp_path.glob("book.bak-*.xlsx")
    assert openpyxl.load_workbook(bak).sheetnames == ["old"]
    assert "WARNING" not in result.stderr


@needs_non_root
def test_cli_locked_xlsx_exit_1_backup_kept_original_unchanged(tmp_path, run_script):
    target = tmp_path / "book.xlsx"
    build_recap(target)
    original = target.read_bytes()
    run, path = make_run(tmp_path, good_report())
    os.chmod(target, stat.S_IREAD)
    try:
        for flag in ("--append", "--overwrite"):
            result = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, flag)
            assert result.returncode == 1
            assert "is open in another program or read-only" in result.stderr and "ERROR:" in result.stderr
            assert result.stdout == ""
    finally:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    assert target.read_bytes() == original
    assert len(list(tmp_path.glob("book.bak-*.xlsx"))) >= 1
    assert not [p for p in tmp_path.iterdir() if ".tmp-" in p.name]


def test_cli_header_mismatch_on_csv_append_exit_1(tmp_path, run_script):
    target = tmp_path / "ts.csv"
    rt.write_csv(target, rt.TIMESHEET_HEADERS, [], append=False)
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", target, "--append")
    assert result.returncode == 1 and "header differs" in result.stderr


def save_target(name, target):
    cfg = wsconfig.default_config()
    cfg["me"]["name"] = "Alex"
    cfg["targets"][name] = target
    wsconfig.save_config(cfg)


def test_cli_target_needs_xlsx_or_csv_and_a_known_name(tmp_path, run_script):
    run, path = make_run(tmp_path, good_report())
    md = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "a.md",
                    "--target", "weekly")
    assert md.returncode == 2 and "targets need .xlsx or .csv" in md.stderr
    save_target("other", {"sheet": None, "header_row": 1, "row_per": "report", "section": None, "columns": {}})
    unknown = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "a.xlsx",
                         "--target", "nope")
    assert unknown.returncode == 2 and "nope" in unknown.stderr and "other" in unknown.stderr


def test_cli_target_xlsx_appends_under_the_header_row(tmp_path, run_script):
    save_target("notes", {"sheet": "Weekly Recap", "header_row": 4, "row_per": "report", "section": None,
                          "columns": {"Week": "Wk of {week_monday:%b %-d}", "Person": "{me.name}",
                                      "Notes": "{highlights}"}})
    book = tmp_path / "recap.xlsx"
    build_recap(book)
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", book, "--append",
                        "--target", "notes")
    assert result.returncode == 0, result.stderr
    ws = openpyxl.load_workbook(book)["Weekly Recap"]
    assert [c.value for c in ws[10]][:3] == ["Wk of Dec 7", "Alex", "- Shipped login — إطلاق"]
    assert ws.max_row == 10


def test_cli_target_csv_new_file(tmp_path, run_script):
    save_target("todos", {"sheet": None, "header_row": 1, "row_per": "item", "section": "action_items",
                          "columns": {"Task": "{text}", "Client": "{client}"}})
    rep = good_report(sections={"action_items": [entry("Ship it", [ITEM.id]), entry("Test it", [ITEM.id])]})
    run, path = make_run(tmp_path, rep)
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "t.csv",
                        "--target", "todos")
    assert result.returncode == 0, result.stderr
    (written,) = tmp_path.glob("*-t.csv")
    rows = list(csv.reader(io.StringIO(written.read_bytes().decode("utf-8-sig"))))
    assert rows == [["Task", "Client"], ["Ship it", "Woodgrove"], ["Test it", "Woodgrove"]]


def test_cli_target_unknown_field_exit_2_and_writes_nothing(tmp_path, run_script):
    save_target("bad", {"sheet": None, "header_row": 1, "row_per": "report", "section": None,
                        "columns": {"X": "{bogus}"}})
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "t.csv",
                        "--target", "bad")
    assert result.returncode == 2 and "bogus" in result.stderr
    assert not list(tmp_path.glob("*-t.csv"))


def test_cli_missing_column_on_append_leaves_no_backup(tmp_path, run_script):
    save_target("bad", {"sheet": "Weekly Recap", "header_row": 4, "row_per": "report", "section": None,
                        "columns": {"Nope": "{highlights}"}})
    book = tmp_path / "recap.xlsx"
    build_recap(book)
    before = book.read_bytes()
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", book, "--append",
                        "--target", "bad")
    assert result.returncode == 1 and "Nope" in result.stderr
    assert book.read_bytes() == before and not list(tmp_path.glob("recap.bak-*"))


def test_cli_warning_mentions_tables(tmp_path, run_script):
    from openpyxl.worksheet.table import Table
    book = tmp_path / "tbl.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "woodgrove"
    ws.append(rt.FLAT_HEADERS)
    ws.append(["d", "woodgrove", "s", "old", "git", ""])
    ws.add_table(Table(displayName="T1", ref="A1:F2"))
    wb.save(book)
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", book, "--append")
    assert result.returncode == 0, result.stderr
    assert re.search(r"WARNING: .*tbl\.xlsx has tables;.*outside.*Backup: ", result.stderr)


def test_cli_csv_target_with_a_header_row_other_than_1_is_a_usage_error(tmp_path, run_script):
    save_target("recap", {"sheet": "Weekly Recap", "header_row": 4, "row_per": "report", "section": None,
                          "columns": {"Notes": "{highlights}"}})
    run, path = make_run(tmp_path, good_report())
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "t.csv",
                        "--target", "recap")
    assert result.returncode == 2 and "header_row" in result.stderr and ".csv" in result.stderr
    assert not list(tmp_path.glob("*-t.csv"))


def test_cli_csv_neutralizes_report_text(tmp_path, run_script):
    rep = good_report(sections={"highlights": [entry("=HYPERLINK(\"http://evil\")", [ITEM.id])]})
    run, path = make_run(tmp_path, rep)
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "t.csv")
    assert result.returncode == 0, result.stderr
    (written,) = tmp_path.glob("*-t.csv")
    assert read_csv(written)[1][3] == "'=HYPERLINK(\"http://evil\")"


def test_cli_report_dates_follow_the_run_json_zone(tmp_path, run_script):
    late = Item(id="git:woodgrove:portal:late", kind="commit", start="2026-12-08T23:30:00+00:00", end=None, client="woodgrove",
                source="git", title="t")
    rep = good_report(sections={"highlights": [entry("Late", ["git:woodgrove:portal:late"])]})
    run, path = make_run(tmp_path, rep, items=[late])
    (run / "run.json").write_text(json.dumps({"clients": {"woodgrove": {"tz": "Africa/Cairo"}}}), encoding="utf-8")
    result = run_script("render.py", "file", "--run", run, "--report", path, "--out", tmp_path / "t.csv")
    assert result.returncode == 0, result.stderr
    (written,) = tmp_path.glob("*-t.csv")
    assert read_csv(written)[1][0] == "2026-12-09"
