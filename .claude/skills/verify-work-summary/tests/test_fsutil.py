import json
import os

import pytest

from ws.cli import RuntimeFailure
from ws.fsutil import write_json_atomic, write_text_atomic


def test_write_json_atomic_writes_indented_utf8(tmp_path):
    target = tmp_path / "sub" / "out.json"
    write_json_atomic(target, {"name": "caf\u00e9", "n": [1, 2]}, what="the test file")
    text = target.read_text(encoding="utf-8")
    assert text == '{\n  "name": "caf\u00e9",\n  "n": [\n    1,\n    2\n  ]\n}\n'
    assert [p.name for p in target.parent.iterdir()] == ["out.json"]


def test_failure_keeps_target_and_removes_temp(tmp_path, monkeypatch):
    target = tmp_path / "out.json"
    write_json_atomic(target, {"v": 1}, what="the test file")

    def boom(src, dst):
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(RuntimeFailure) as info:
        write_json_atomic(target, {"v": 2}, what="the test file")
    assert str(info.value).startswith("cannot write the test file: ")
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["out.json"]


def test_unserializable_data_leaves_nothing(tmp_path):
    target = tmp_path / "out.json"
    with pytest.raises(TypeError):
        write_json_atomic(target, {"v": object()}, what="the test file")
    assert list(tmp_path.iterdir()) == []


def test_write_text_atomic_uses_lf(tmp_path):
    target = tmp_path / "out.jsonl"
    write_text_atomic(target, "a\nb\n", what="x")
    assert target.read_bytes() == b"a\nb\n"
