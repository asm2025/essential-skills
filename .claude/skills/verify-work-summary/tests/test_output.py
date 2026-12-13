from datetime import datetime
from pathlib import Path

import pytest

from ws.cli import UsageError
from ws.output import is_bare_type, output_format, resolve_output

NOW = datetime(2026, 12, 12, 14, 30, 5)


def resolve(out, tmp_path, **kw):
    kw.setdefault("output_dir", tmp_path / "default")
    kw.setdefault("report_type", "timesheet")
    kw.setdefault("who", "woodgrove")
    kw.setdefault("now", NOW)
    kw.setdefault("append", False)
    kw.setdefault("overwrite", False)
    return resolve_output(out, **kw)


def test_path_gets_timestamp(tmp_path):
    assert resolve("D:/out/ts.xlsx", tmp_path) == Path("D:/out/20261212143005-ts.xlsx")


def test_relative_path_gets_timestamp(tmp_path):
    assert resolve("notes.md", tmp_path) == Path("20261212143005-notes.md")


def test_bare_type(tmp_path):
    assert resolve("xlsx", tmp_path) == tmp_path / "default" / "20261212143005-timesheet-woodgrove.xlsx"
    assert resolve("md", tmp_path, report_type="standup", who="combined").name == "20261212143005-standup-combined.md"
    assert resolve("CSV", tmp_path).suffix == ".csv"


def test_who_is_made_safe_for_a_file_name(tmp_path):
    assert resolve("md", tmp_path, who="a/b c:d").name == "20261212143005-timesheet-a-b-c-d.md"


def test_append_exact_and_must_exist(tmp_path):
    target = tmp_path / "log.csv"
    with pytest.raises(UsageError, match="does not exist"):
        resolve(str(target), tmp_path, append=True)
    target.write_text("x", encoding="utf-8")
    assert resolve(str(target), tmp_path, append=True) == target


def test_overwrite_exact_even_when_missing_or_present(tmp_path):
    target = tmp_path / "log.xlsx"
    assert resolve(str(target), tmp_path, overwrite=True) == target
    target.write_text("x", encoding="utf-8")
    assert resolve(str(target), tmp_path, overwrite=True) == target


def test_append_and_overwrite_together_refused(tmp_path):
    with pytest.raises(UsageError, match="only one"):
        resolve(str(tmp_path / "a.md"), tmp_path, append=True, overwrite=True)


def test_bare_type_with_append_refused(tmp_path):
    with pytest.raises(UsageError, match="path"):
        resolve("xlsx", tmp_path, append=True)


def test_existing_without_flag_refused(tmp_path):
    existing = tmp_path / "20261212143005-ts.xlsx"
    existing.write_text("x", encoding="utf-8")
    with pytest.raises(UsageError, match="exists"):
        resolve(str(tmp_path / "ts.xlsx"), tmp_path)


def test_unknown_ext(tmp_path):
    with pytest.raises(UsageError, match=r"\.pdf"):
        resolve(str(tmp_path / "ts.pdf"), tmp_path)
    with pytest.raises(UsageError):
        resolve(str(tmp_path / "noext"), tmp_path)
    with pytest.raises(UsageError):
        resolve(str(tmp_path / "x.pdf"), tmp_path, append=True)


def test_output_format():
    assert output_format("md") == "md"
    assert output_format("D:/out/Report.XLSX") == "xlsx"
    assert output_format("a.csv") == "csv"
    assert output_format("x.html") == "html"
    with pytest.raises(UsageError, match=r"use \.md, \.html, \.xlsx, or \.csv"):
        output_format("a.pdf")


def test_is_bare_type():
    assert is_bare_type("md") and is_bare_type("XLSX") and is_bare_type("csv") and is_bare_type("html")
    assert not is_bare_type("a.md") and not is_bare_type("out/md") and not is_bare_type("pdf")
