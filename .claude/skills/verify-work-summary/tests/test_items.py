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
        id=f"git:portal:{n}", source="git", kind="commit",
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
        sample(1, client="vigilix", people=["ahmed.assem@vigilix.com"], refs=["PMNV-33"],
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
    got = item_from_dict({**d, "people": ['"Ahmed" <Ahmed.Assem@Vigilix.com>', "B@C.D"]})
    assert got.people == ["ahmed.assem@vigilix.com", "b@c.d"]
    with pytest.raises(ItemError, match="people"):
        item_from_dict({**d, "people": ["/O=EXCHANGELABS/OU=X/CN=Y"]})


def test_missing_end_is_null():
    d = dict(sample().__dict__)
    del d["end"]
    assert item_from_dict(d).end is None


def test_extract_refs():
    assert extract_refs("Fix PMNV-33 and VGX-2", "branch feature/PMNV-33") == ["PMNV-33", "VGX-2"]
    assert extract_refs("utf-8") == []
    assert extract_refs("", "no refs here") == []
    assert extract_refs("A1-7 x") == ["A1-7"]


def test_bare_address():
    assert bare_address('"Ahmed" <Ahmed.Assem@Vigilix.com>') == "ahmed.assem@vigilix.com"
    assert bare_address("/O=EXCHANGELABS/OU=...") is None
    assert bare_address("Ahmed.Assem@Vigilix.com") == "ahmed.assem@vigilix.com"
    assert bare_address("Assem, Ahmed <a@b.c>") == "a@b.c"
    assert bare_address("  <A@B.C>  ") == "a@b.c"
    assert bare_address("mailto:A@B.C") == "a@b.c"
    assert bare_address("") is None
    assert bare_address("Ahmed Assem") is None
