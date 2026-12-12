import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parents[3]
SCRIPTS = REPO / "skills" / "work-summary" / "scripts"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("WORK_SUMMARY_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("WORK_SUMMARY_CONFIG", raising=False)


@pytest.fixture(autouse=True)
def fake_keyring(tmp_path, monkeypatch):
    import keyring
    from fakekeyring import FileKeyring

    monkeypatch.setenv("WORK_SUMMARY_FAKE_KEYRING", str(tmp_path / "keyring.json"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "fakekeyring.FileKeyring")
    existing = os.environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", str(TESTS) + (os.pathsep + existing if existing else ""))
    previous = keyring.get_keyring()
    keyring.set_keyring(FileKeyring())
    yield
    keyring.set_keyring(previous)


@pytest.fixture
def run_script():
    """run_script(name, *args, input=None) runs skills/work-summary/scripts/<name> with this Python."""

    def run(name, *args, input=None):
        script = SCRIPTS / name
        return subprocess.run(
            [sys.executable, str(script), *map(str, args)],
            input=input, capture_output=True, text=True, encoding="utf-8",
            env=os.environ.copy(), cwd=REPO,
        )

    return run
