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


@pytest.fixture(scope="session")
def empty_git_config(tmp_path_factory):
    """One empty config file for the whole session, outside every test's own tmp_path (tests list it)."""
    path = tmp_path_factory.mktemp("gitconfig") / "empty-gitconfig"
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def isolated_git_config(empty_git_config, monkeypatch):
    """The machine's git config (a global user, a commit template, signing) never reaches a test."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_git_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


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


@pytest.fixture(autouse=True)
def fresh_origin_cache():
    """origin_url remembers a repo's origin for the length of a run; no test may see another's."""
    from ws import remotes

    remotes.clear_origin_cache()
    yield
    remotes.clear_origin_cache()


@pytest.fixture(autouse=True)
def no_real_ssh(monkeypatch):
    """`ssh -G` (an SSH host alias lookup) never runs for real: it would read the machine's ~/.ssh/config.

    It fails like a missing `ssh`, so the host stays as written. A test that needs an answer patches
    `remotes.subprocess.run` itself, on top of this. Child processes started through `run_script` are
    not stubbed: they run the real `ssh` if a script asks for it.
    """
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and list(cmd[:2]) == ["ssh", "-G"]:
            raise OSError("ssh is not run in tests")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)


@pytest.fixture(autouse=True)
def no_session_tokens():
    """A token a test signs in for lives in memory only; no test may see another's."""
    from ws import graph_auth

    graph_auth.SESSIONS.clear()
    yield
    graph_auth.SESSIONS.clear()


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
