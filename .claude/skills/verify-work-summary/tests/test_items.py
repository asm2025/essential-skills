import json

import pytest

from ws.cli import RuntimeFailure
from ws.items import (
    Item,
    ItemError,
    bare_address,
    extract_refs,
    item_from_dict,
    read_items,
    write_items,
)


def sample(n=1, **over):
    base = dict(
        id=f"git:woodgrove:portal:{n}", source="git", kind="commit",
        start="2026-12-08T10:05:00-05:00", end=None, title=f"Fix thing {n}",
    )
    base.update(over)
    return Item(**base)


def test_defaults_are_independent():
    a, b = sample(1), sample(2)
    a.people.append("x@y.z")
    assert b.people == [] and b.refs == [] and b.flags == [] and b.sources == []
    assert (a.detail, a.client, a.project, a.link, a.thread) == ("", None, None, None, None)


def test_roundtrip(tmp_path):
    items = [
        sample(1, client="woodgrove", people=["alex.morgan@woodgrove.com"], refs=["PMNV-33"],
               detail="3 files, +42 -7", project="portal"),
        sample(2, kind="meeting", end="2026-12-08T11:00:00-05:00", flags=["important"],
               title="Standup \u0627\u062c\u062a\u0645\u0627\u0639", thread="t1", sources=["a", "b"]),
        sample(3, kind="email_sent", source="graph", link="https://example.com/x"),
    ]
    path = tmp_path / "out" / "items.jsonl"
    assert write_items(path, items) == 3
    assert read_items(path) == items
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[1])["title"] == "Standup \u0627\u062c\u062a\u0645\u0627\u0639"


def test_write_accepts_generator(tmp_path):
    path = tmp_path / "i.jsonl"
    assert write_items(path, (sample(n) for n in range(4))) == 4


def test_read_skips_blank_lines(tmp_path):
    path = tmp_path / "i.jsonl"
    write_items(path, [sample(1)])
    path.write_text(path.read_text(encoding="utf-8") + "\n\n", encoding="utf-8")
    assert len(read_items(path)) == 1


def test_read_reports_line_number(tmp_path):
    path = tmp_path / "i.jsonl"
    write_items(path, [sample(1)])
    path.write_text(path.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
    with pytest.raises(ItemError, match="line 2"):
        read_items(path)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "cp1256"])
def test_read_names_a_file_that_is_not_utf8(tmp_path, encoding):
    path = tmp_path / "items-connector-m365.jsonl"
    line = json.dumps(sample(1).__dict__, ensure_ascii=False) + "\n"
    path.write_bytes((line + "\u0627\u062c\u062a\u0645\u0627\u0639\n").encode(encoding, errors="replace"))
    with pytest.raises(ItemError, match="items-connector-m365.jsonl.*UTF-8") as info:
        read_items(path)
    assert "Traceback" not in str(info.value)


def test_read_accepts_a_utf8_byte_order_mark(tmp_path):
    path = tmp_path / "i.jsonl"
    path.write_bytes(b"\xef\xbb\xbf" + (json.dumps(sample(1).__dict__) + "\n").encode("utf-8"))
    assert len(read_items(path)) == 1


def test_write_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "i.jsonl"
    write_items(path, [sample(1)])
    before = path.read_bytes()

    def boom(src, dst):
        raise PermissionError(13, "locked", str(dst))

    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(ItemError, match="cannot write"):
        write_items(path, [sample(2), sample(3)])
    assert path.read_bytes() == before  # the old file is whole
    assert [p.name for p in tmp_path.iterdir()] == ["i.jsonl"]  # and no temp file is left


def test_item_error_is_runtime_failure():
    assert issubclass(ItemError, RuntimeFailure)


def test_rejects_unknown_kind_and_flag():
    d = json.loads(json.dumps(sample().__dict__))
    with pytest.raises(ItemError, match="kind"):
        item_from_dict({**d, "kind": "tweet"})
    with pytest.raises(ItemError, match="flag"):
        item_from_dict({**d, "flags": ["urgent"]})


def test_rejects_naive_time():
    d = dict(sample().__dict__)
    with pytest.raises(ItemError, match="start"):
        item_from_dict({**d, "start": "2026-12-08T10:05:00"})
    with pytest.raises(ItemError, match="end"):
        item_from_dict({**d, "end": "2026-12-08T11:00:00"})
    with pytest.raises(ItemError, match="start"):
        item_from_dict({**d, "start": "yesterday"})


def test_accepts_z_suffix():
    d = dict(sample().__dict__)
    assert item_from_dict({**d, "start": "2026-12-08T10:05:00Z"}).start == "2026-12-08T10:05:00Z"


def test_rejects_unknown_key_and_missing_required():
    d = dict(sample().__dict__)
    with pytest.raises(ItemError, match="bogus"):
        item_from_dict({**d, "bogus": 1})
    del d["title"]
    with pytest.raises(ItemError, match="title"):
        item_from_dict(d)


def test_rejects_wrong_types():
    d = dict(sample().__dict__)
    with pytest.raises(ItemError):
        item_from_dict({**d, "refs": "PMNV-33"})
    with pytest.raises(ItemError):
        item_from_dict({**d, "title": 5})


def test_people_are_normalized_and_validated():
    d = dict(sample().__dict__)
    got = item_from_dict({**d, "people": ['"Alex" <Alex.Morgan@Woodgrove.com>', "B@C.D"]})
    assert got.people == ["alex.morgan@woodgrove.com", "b@c.d"]
    with pytest.raises(ItemError, match="people"):
        item_from_dict({**d, "people": ["/O=EXCHANGELABS/OU=X/CN=Y"]})


def test_missing_end_is_null():
    d = dict(sample().__dict__)
    del d["end"]
    assert item_from_dict(d).end is None


def test_extract_refs():
    assert extract_refs("Fix PMNV-33 and WGB-2", "branch feature/PMNV-33") == ["PMNV-33", "WGB-2"]
    assert extract_refs("utf-8") == []
    assert extract_refs("", "no refs here") == []
    assert extract_refs("A1-7 x") == ["A1-7"]


def test_bare_address():
    assert bare_address('"Alex" <Alex.Morgan@Woodgrove.com>') == "alex.morgan@woodgrove.com"
    assert bare_address("/O=EXCHANGELABS/OU=...") is None
    assert bare_address("Alex.Morgan@Woodgrove.com") == "alex.morgan@woodgrove.com"
    assert bare_address("Morgan, Alex <a@b.c>") == "a@b.c"
    assert bare_address("  <A@B.C>  ") == "a@b.c"
    assert bare_address("mailto:A@B.C") == "a@b.c"
    assert bare_address("") is None
    assert bare_address("Alex Morgan") is None


# Fathom connector items in the shape the live connector gives (list_meetings has the date only and
# invitees by display name): one timed from its calendar meeting, one with no calendar meeting.
FATHOM_LINES = [
    {"id": "fathom:208293331", "source": "fathom", "kind": "meeting", "client": None,
     "start": "2026-12-01T17:00:00+02:00", "end": "2026-12-01T17:30:00+02:00", "title": "R&D standup",
     "detail": "Demo VMs are ready.\n\nAction items:\n- Review the repo cleanup plan",
     "link": "https://fathom.video/calls/918483061", "people": [], "refs": [], "flags": ["action_item"],
     "project": None, "thread": None, "sources": []},
    {"id": "fathom:205926643", "source": "fathom", "kind": "meeting", "client": None,
     "start": "2026-11-23T00:00:00-05:00", "end": None, "title": "Vendor demo - internal discussion",
     "detail": "Internal sync on a vendor demo.", "link": "https://fathom.video/calls/910264060",
     "people": [], "refs": [], "flags": [], "project": None, "thread": None, "sources": []},
]


def test_fathom_items_in_the_live_shape_are_read(tmp_path):
    path = tmp_path / "items-connector-fathom.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in FATHOM_LINES), encoding="utf-8")
    timed, untimed = read_items(path)
    assert (timed.kind, timed.end, timed.flags) == ("meeting", "2026-12-01T17:30:00+02:00", ["action_item"])
    assert (untimed.end, untimed.people, untimed.client) == (None, [], None)
