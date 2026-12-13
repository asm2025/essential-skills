import hashlib
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from ws.items import item_from_dict
from ws.period import resolve_period
from ws.sources import CONFIGURED, READERS
from ws.sources.base import RunContext, TargetUnavailable
from ws.sources.transcripts import (
    TranscriptError,
    collect_transcripts,
    configured,
    parse_transcript_file,
    read_folder,
)

TORONTO = ZoneInfo("America/Toronto")
MON_FRI = ["mon", "tue", "wed", "thu", "fri"]
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
PERIOD = resolve_period(
    None, start=date(2026, 12, 7), end=date(2026, 12, 11), tz=TORONTO, work_week=MON_FRI, now=NOW
)

VTT = (
    "WEBVTT\n\n"
    "00:00:01.000 --> 00:00:04.000\n<v Alice Smith>Hello team.</v>\n\n"
    "00:00:05.000 --> 00:01:30.500\n<v Bob Jones>Let us start.</v>\n\n"
    "00:01:31.000 --> 00:25:10.250\n<v Alice Smith>Wrap up.</v>\n"
)
SRT = (
    "1\n00:00:01,000 --> 00:00:04,000\nHello there.\n\n"
    "2\n00:00:05,000 --> 01:02:03,500\nGoodbye now.\n"
)


def ctx(deep=False):
    return RunContext(run_dir=Path("."), deep=deep, now=NOW)


def write(folder, name, text, mtime=None):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime.timestamp(), mtime.timestamp()))
    return path


def utc(moment):
    return moment.astimezone(timezone.utc)


def key(folder):
    return hashlib.sha1(Path(folder).resolve().as_posix().encode("utf-8")).hexdigest()[:8]


def collect(folders, period=PERIOD, deep=False, client="woodgrove", client_cfg=None):
    cfg = client_cfg or {"transcript_folders": [str(f) for f in folders], "timezone": "America/Toronto"}
    return list(collect_transcripts({}, client, cfg, period, ctx(deep)))


def test_date_from_name(tmp_path):
    path = write(tmp_path, "2026-12-08 1430 Sprint review.vtt", VTT)
    record = parse_transcript_file(path, TORONTO)
    assert record.title == "Sprint review"
    assert record.start == datetime(2026, 12, 8, 14, 30, tzinfo=TORONTO)
    assert record.start.utcoffset() == timedelta(hours=-5)


@pytest.mark.parametrize(
    "name, hour, minute",
    [
        ("2026-12-08_14-30_Retro.txt", 14, 30),
        ("2026-12-08T0905 Retro.txt", 9, 5),
        ("2026-12-08 Retro.txt", 0, 0),
        ("Retro 2026-12-08 1630.txt", 16, 30),
        ("2026-12-08 2575 Retro.txt", 0, 0),
    ],
)
def test_date_forms(tmp_path, name, hour, minute):
    record = parse_transcript_file(write(tmp_path, name, "hello"), TORONTO)
    assert record.start == datetime(2026, 12, 8, hour, minute, tzinfo=TORONTO)
    assert record.title.endswith("Retro") or record.title.startswith("Retro")


def test_date_from_docx_created(tmp_path):
    from docx import Document

    document = Document()
    document.add_paragraph("Agenda item one.")
    document.add_paragraph("Decision made.")
    document.core_properties.created = datetime(2026, 12, 9, 15, 0)
    path = tmp_path / "Planning notes.docx"
    document.save(path)
    record = parse_transcript_file(path, TORONTO)
    assert record.title == "Planning notes"
    assert record.start == datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
    assert record.start.astimezone(TORONTO).hour == 10
    assert record.text == "Agenda item one.\nDecision made."
    assert record.end is None and record.speakers == []


def test_mtime_fallback(tmp_path):
    when = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    path = write(tmp_path, "Standup notes.md", "# Notes\nAll good.", mtime=when)
    record = parse_transcript_file(path, TORONTO)
    assert record.title == "Standup notes"
    assert record.start == when
    assert record.text == "# Notes\nAll good."


def test_vtt_end_and_speakers(tmp_path):
    path = write(tmp_path, "2026-12-08 1430 Sprint review.vtt", VTT)
    record = parse_transcript_file(path, TORONTO)
    assert record.speakers == ["Alice Smith", "Bob Jones"]
    assert utc(record.end) == utc(record.start) + timedelta(minutes=25, seconds=10, milliseconds=250)
    assert record.text.splitlines() == [
        "Alice Smith: Hello team.", "Bob Jones: Let us start.", "Alice Smith: Wrap up.",
    ]


def test_srt_end(tmp_path):
    path = write(tmp_path, "2026-12-08 0900 Call.srt", SRT)
    record = parse_transcript_file(path, TORONTO)
    assert utc(record.end) == utc(record.start) + timedelta(hours=1, minutes=2, seconds=3, milliseconds=500)
    assert record.text == "Hello there. Goodbye now."


def test_end_across_dst_change(tmp_path):
    # 01:30 EDT on 2026-11-01 is 05:30Z; the clocks fall back at 02:00 EDT (06:00Z).
    cue = "WEBVTT\n\n00:00:01.000 --> 01:30:00.000\n<v Alice>Long meeting.</v>\n"
    record = parse_transcript_file(write(tmp_path, "2026-11-01 0130 Overnight.vtt", cue), TORONTO)
    assert utc(record.start) == datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc)
    assert utc(record.end) - utc(record.start) == timedelta(hours=1, minutes=30)
    assert utc(record.end) == datetime(2026, 11, 1, 7, 0, tzinfo=timezone.utc)
    assert record.end.utcoffset() == timedelta(hours=-5)


def test_outside_period_dropped(tmp_path):
    write(tmp_path, "2026-12-08 1000 In.txt", "inside")
    write(tmp_path, "2026-11-30 1000 Before.txt", "before")
    write(tmp_path, "2026-12-11 2330 Late.txt", "friday night")
    write(tmp_path, "2026-12-12 0100 After.txt", "after")
    (target, items), = collect([tmp_path])
    assert target == str(tmp_path)
    assert [i.title for i in items] == ["In", "Late"]


def test_truncation_and_deep(tmp_path):
    body = "word " * 1000
    write(tmp_path, "2026-12-08 1000 Long.txt", body)
    (_, short), = collect([tmp_path])
    assert len(short[0].detail) == 2000 and short[0].detail.endswith("…")
    (_, full), = collect([tmp_path], deep=True)
    assert full[0].detail == body.strip()


def test_truncation_covers_speakers_line(tmp_path):
    write(tmp_path, "2026-12-08 1000 Long.vtt", "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v Alice>" + "x " * 3000 + "</v>\n")
    (_, items), = collect([tmp_path])
    assert items[0].detail.startswith("Speakers: Alice\n")
    assert 1990 <= len(items[0].detail) <= 2000 and items[0].detail.endswith("…")


def test_unsupported_ignored(tmp_path):
    write(tmp_path, "2026-12-08 1000 Keep.txt", "keep")
    write(tmp_path, "2026-12-08 1000 Skip.pdf", "pdf")
    write(tmp_path, "2026-12-08 1000 Skip.json", "{}")
    write(tmp_path, "noext", "x")
    (tmp_path / "2026-12-08 1000 Folder.txt").mkdir()
    (_, items), = collect([tmp_path])
    assert [i.title for i in items] == ["Keep"]


def test_arabic_filename(tmp_path):
    path = write(tmp_path, "2026-12-08 مراجعة.txt", "نص الاجتماع")
    record = parse_transcript_file(path, TORONTO)
    assert record.title == "مراجعة"
    (_, items), = collect([tmp_path])
    assert items[0].title == "مراجعة" and items[0].detail == "نص الاجتماع"
    assert items[0].id == f"transcripts:woodgrove:{key(tmp_path)}:2026-12-08 مراجعة.txt"


def test_no_msal_import():
    scripts = Path(__file__).resolve().parents[4] / "skills" / "work-summary" / "scripts"
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import ws.sources.transcripts; "
        "sys.exit(1 if 'msal' in sys.modules else 0)"
    )
    result = subprocess.run([sys.executable, "-c", code, str(scripts)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_item_shape(tmp_path):
    path = write(tmp_path, "2026-12-08 1430 PMNV-33 Sprint review.vtt", VTT)
    (_, items), = collect([tmp_path])
    item = items[0]
    assert item.id == f"transcripts:woodgrove:{key(tmp_path)}:2026-12-08 1430 PMNV-33 Sprint review.vtt"
    assert (item.source, item.kind, item.client) == ("transcripts", "transcript", "woodgrove")
    assert item.title == "PMNV-33 Sprint review"
    assert item.refs == ["PMNV-33"]
    assert item.link == path.resolve().as_uri() and item.link.startswith("file:")
    assert item.people == []
    assert item.start == "2026-12-08T14:30:00-05:00"
    assert utc(datetime.fromisoformat(item.end)) == utc(
        datetime(2026, 12, 8, 14, 55, 10, 250000, tzinfo=TORONTO)
    )
    assert item.detail.splitlines()[0] == "Speakers: Alice Smith, Bob Jones"
    assert item.detail.splitlines()[1] == "Alice Smith: Hello team."
    item_from_dict(item.__dict__)  # matches the schema


def test_speaker_email_becomes_person(tmp_path):
    write(
        tmp_path, "2026-12-08 1000 Call.vtt",
        "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n<v Ann.Lee@Example.com>Hi.</v>\n\n"
        "00:00:05.000 --> 00:00:06.000\n<v Bob>Hello.</v>\n",
    )
    (_, items), = collect([tmp_path])
    assert items[0].people == ["ann.lee@example.com"]


def test_only_top_level_read(tmp_path):
    write(tmp_path, "2026-12-08 1000 Top.txt", "top")
    write(tmp_path / "nested", "2026-12-08 1000 Deep.txt", "deep")
    (_, items), = collect([tmp_path])
    assert [i.title for i in items] == ["Top"]


def test_missing_folder_is_skipped_others_continue(tmp_path):
    good = tmp_path / "good"
    write(good, "2026-12-08 1000 Ok.txt", "ok")
    reader = collect_transcripts(
        {}, "woodgrove",
        {"transcript_folders": [str(tmp_path / "nope"), str(good)], "timezone": "America/Toronto"},
        PERIOD, ctx(),
    )
    with pytest.raises(TargetUnavailable) as excinfo:
        next(reader)
    assert excinfo.value.reason == "folder not found"
    target, items = next(reader)
    assert target == str(good) and [i.title for i in items] == ["Ok"]


def test_name_date_uses_client_zone(tmp_path):
    write(tmp_path, "2026-12-08 1430 Call.txt", "x")
    cfg = {"transcript_folders": [str(tmp_path)], "timezone": "Africa/Cairo"}
    (_, items), = collect([tmp_path], client_cfg=cfg)
    assert items[0].start == "2026-12-08T14:30:00+02:00"


def test_unparsable_file_skipped_and_counted(tmp_path):
    write(tmp_path, "2026-12-08 1000 Good.txt", "good")
    (tmp_path / "2026-12-08 1100 Broken.docx").write_bytes(b"not a zip")
    with pytest.raises(TranscriptError):
        parse_transcript_file(tmp_path / "2026-12-08 1100 Broken.docx", TORONTO)
    result = read_folder("woodgrove", str(tmp_path), PERIOD, TORONTO, False)
    assert [i.title for i in result.items] == ["Good"] and result.skipped == 1
    assert result.docx_missing is False
    (_, via_reader), = collect([tmp_path])
    assert [i.title for i in via_reader] == ["Good"]


def test_skipped_files_warn_on_stderr(tmp_path, capsys):
    write(tmp_path, "2026-12-08 1000 Good.txt", "good")
    (tmp_path / "2026-12-08 1100 Broken.docx").write_bytes(b"not a zip")
    (tmp_path / "2026-12-08 1200 Broken too.docx").write_bytes(b"also not a zip")
    collect([tmp_path])
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"WARNING: skipped 2 unreadable transcript file(s) in {tmp_path}\n"
    )


def test_no_warning_when_nothing_skipped(tmp_path, capsys):
    write(tmp_path, "2026-12-08 1000 Good.txt", "good")
    collect([tmp_path])
    assert capsys.readouterr().err == ""


def test_missing_python_docx_skips_only_docx(tmp_path, capsys, monkeypatch):
    from docx import Document

    document = Document()
    document.add_paragraph("notes")
    document.save(tmp_path / "2026-12-08 1100 Notes.docx")
    write(tmp_path, "2026-12-08 1000 Plain.txt", "plain")
    monkeypatch.setitem(sys.modules, "docx", None)  # `from docx import ...` now raises ImportError
    (_, items), = collect([tmp_path])
    assert [i.title for i in items] == ["Plain"]
    assert capsys.readouterr().err == (
        f"WARNING: skipped 1 unreadable transcript file(s) in {tmp_path} (python-docx is not installed)\n"
    )


def test_file_far_outside_period_by_name_is_not_parsed(tmp_path):
    (tmp_path / "2026-06-01 1000 Old.docx").write_bytes(b"not a zip")  # parsing it would count as skipped
    (tmp_path / "2027-01-20 1000 Later.docx").write_bytes(b"not a zip")
    result = read_folder("woodgrove", str(tmp_path), PERIOD, TORONTO, False)
    assert result.items == [] and result.skipped == 0


def test_file_near_period_edge_by_name_is_still_parsed(tmp_path):
    (tmp_path / "2026-12-06 2300 Edge.docx").write_bytes(b"not a zip")  # within a day of the start
    result = read_folder("woodgrove", str(tmp_path), PERIOD, TORONTO, False)
    assert result.skipped == 1


def test_same_file_name_in_two_folders_gets_distinct_ids(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    write(one, "2026-12-08 1000 Standup.txt", "first")
    write(two, "2026-12-08 1000 Standup.txt", "second")
    results = collect([one, two])
    ids = [item.id for _, items in results for item in items]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert ids[0] == f"transcripts:woodgrove:{key(one)}:2026-12-08 1000 Standup.txt"
    assert ids[1] == f"transcripts:woodgrove:{key(two)}:2026-12-08 1000 Standup.txt"


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be"])
def test_utf16_bom_is_decoded(tmp_path, encoding):
    raw = "مراجعة meeting".encode(encoding)
    if encoding == "utf-16-be":
        raw = b"\xfe\xff" + raw
    path = tmp_path / "2026-12-08 1000 Wide.txt"
    path.write_bytes(raw)
    assert parse_transcript_file(path, TORONTO).text == "مراجعة meeting"
    vtt = tmp_path / "2026-12-08 1100 Wide.vtt"
    vtt.write_bytes("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n<v Ann>Hi</v>\n".encode("utf-16"))
    record = parse_transcript_file(vtt, TORONTO)
    assert record.speakers == ["Ann"] and record.text == "Ann: Hi"


def test_utf32_bom_is_decoded_not_mistaken_for_utf16(tmp_path):
    import codecs

    for bom, encoding in ((codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be")):
        path = tmp_path / f"2026-12-08 1000 Wide {encoding}.txt"
        path.write_bytes(bom + "meeting notes".encode(encoding))
        assert parse_transcript_file(path, TORONTO).text == "meeting notes"


def test_a_file_name_time_in_a_spring_forward_gap_keeps_the_offset_before_the_change(tmp_path):
    # 2026-03-08 02:30 does not exist in Toronto (clocks go 02:00 -> 03:00).
    path = tmp_path / "2026-03-08 0230 Gap.txt"
    path.write_text("x", encoding="utf-8")
    record = parse_transcript_file(path, TORONTO)
    assert record.start.isoformat() == "2026-03-08T02:30:00-05:00"
    assert record.start.astimezone(timezone.utc) == datetime(2026, 3, 8, 7, 30, tzinfo=timezone.utc)  # 03:30 EDT


def test_invalid_utf8_is_replaced(tmp_path):
    path = tmp_path / "2026-12-08 1000 Odd.txt"
    path.write_bytes(b"caf\xe9 meeting")
    assert parse_transcript_file(path, TORONTO).text == "caf� meeting"


def test_registered_and_configured():
    assert "transcripts" in READERS and "transcripts" in CONFIGURED
    assert list(READERS)[-1] == "transcripts"
    assert configured({"transcript_folders": ["a"]}) is True
    assert configured({"transcript_folders": []}) is False
    assert configured({}) is False
    assert CONFIGURED["transcripts"]({"transcript_folders": ["a"]}) is True
