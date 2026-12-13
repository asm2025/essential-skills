import json
import os
from pathlib import Path

import keyring.errors
import pytest

import ws.keychain as keychain
from ws.keychain import KeychainUnavailable, delete_secret, get_secret, set_secret


def write_config(workspaces):
    home = Path(os.environ["WORK_SUMMARY_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "version": 1, "me": {"name": "Alex"}, "settings": {}, "audiences": {}, "targets": {}, "rules": [],
        "clients": {"woodgrove": {
            "domains": [], "timezone": "America/Toronto", "work_week": ["mon", "tue", "wed", "thu", "fri"],
            "author_emails": [], "repos": [],
            "bitbucket": [{"workspace": w, "email": f"me@{w}.com"} for w in workspaces],
        }},
    }
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


def stored():
    path = Path(os.environ["WORK_SUMMARY_FAKE_KEYRING"])
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_keychain_roundtrip():
    assert keychain.SERVICE == "work-summary"
    assert get_secret("bitbucket:acme") is None
    set_secret("bitbucket:acme", "abc")
    assert get_secret("bitbucket:acme") == "abc"
    assert stored() == {"work-summary\nbitbucket:acme": "abc"}
    delete_secret("bitbucket:acme")
    assert get_secret("bitbucket:acme") is None
    delete_secret("bitbucket:acme")  # deleting a missing secret is not an error


def test_keychain_unavailable(monkeypatch):
    def broken(*args):
        raise keyring.errors.NoKeyringError("no backend")

    monkeypatch.setattr(keyring, "get_password", broken)
    monkeypatch.setattr(keyring, "set_password", broken)
    monkeypatch.setattr(keyring, "delete_password", broken)
    for call in (lambda: get_secret("x"), lambda: set_secret("x", "y"), lambda: delete_secret("x")):
        with pytest.raises(KeychainUnavailable):
            call()


@pytest.mark.parametrize("error", [OSError("dbus gone"), RuntimeError("native"), ValueError("bad"), PermissionError("locked")])
def test_any_backend_failure_is_keychain_unavailable(monkeypatch, error):
    def broken(*args):
        raise error

    monkeypatch.setattr(keyring, "get_password", broken)
    monkeypatch.setattr(keyring, "set_password", broken)
    monkeypatch.setattr(keyring, "delete_password", broken)
    for call in (lambda: get_secret("x"), lambda: set_secret("x", "y"), lambda: delete_secret("x")):
        with pytest.raises(KeychainUnavailable, match="the OS keychain is not available"):
            call()


def test_delete_tells_an_absent_secret_from_a_failed_delete(monkeypatch):
    calls = []

    def refuse(service, name):
        calls.append(name)
        raise keyring.errors.PasswordDeleteError("access denied")

    delete_secret("absent")  # nothing stored: not an error, and the backend is never asked to delete
    set_secret("x", "y")
    monkeypatch.setattr(keyring, "delete_password", refuse)
    delete_secret("absent")
    assert calls == []
    with pytest.raises(KeychainUnavailable, match="could not delete x.*access denied"):
        delete_secret("x")
    assert get_secret("x") == "y"


def test_set_status_remove(run_script):
    write_config(["acme", "other"])
    result = run_script("auth.py", "bitbucket", "set-token", "acme", input="abc\n")
    assert result.returncode == 0, result.stderr
    assert "abc" not in result.stdout + result.stderr
    assert stored() == {"work-summary\nbitbucket:acme": "abc"}

    status = run_script("auth.py", "status")
    assert status.returncode == 0, status.stderr
    lines = status.stdout.splitlines()
    assert "acme: token set" in lines
    assert "other: no token" in lines
    assert "abc" not in status.stdout + status.stderr

    removed = run_script("auth.py", "bitbucket", "remove-token", "acme")
    assert removed.returncode == 0, removed.stderr
    assert stored() == {}
    assert "acme: no token" in run_script("auth.py", "status").stdout.splitlines()


def test_set_token_strips_surrounding_whitespace(run_script):
    result = run_script("auth.py", "bitbucket", "set-token", "acme", input="  abc def \r\n")
    assert result.returncode == 0, result.stderr
    assert stored() == {"work-summary\nbitbucket:acme": "abc def"}


def test_set_token_empty_is_a_usage_error(run_script):
    result = run_script("auth.py", "bitbucket", "set-token", "acme", input="\n")
    assert result.returncode == 2
    assert "no token" in result.stderr
    assert stored() == {}


def test_token_is_never_an_argument(run_script):
    result = run_script("auth.py", "bitbucket", "set-token", "acme", "abc", input="abc\n")
    assert result.returncode == 2
    assert stored() == {}


def test_workspace_is_resolved_against_the_config_case_insensitively(run_script):
    write_config(["Acme"])
    assert run_script("auth.py", "bitbucket", "set-token", "ACME", input="abc\n").returncode == 0
    assert stored() == {"work-summary\nbitbucket:Acme": "abc"}  # the configured spelling
    assert "Acme: token set" in run_script("auth.py", "status").stdout.splitlines()
    assert run_script("auth.py", "bitbucket", "remove-token", "acme").returncode == 0
    assert stored() == {}


def test_workspace_not_in_the_config_is_used_as_typed(run_script):
    write_config(["acme"])
    assert run_script("auth.py", "bitbucket", "set-token", "Other", input="abc\n").returncode == 0
    assert stored() == {"work-summary\nbitbucket:Other": "abc"}


def test_secret_name():
    assert keychain.secret_name("bitbucket", "acme") == "bitbucket:acme"


def test_remove_missing_token(run_script):
    result = run_script("auth.py", "bitbucket", "remove-token", "ghost")
    assert result.returncode == 0
    assert "no token" in result.stdout


def test_status_without_config_exits_1(run_script):
    result = run_script("auth.py", "status")
    assert result.returncode == 1
    assert "no config at" in result.stderr


def test_status_lists_a_workspace_once(run_script):
    write_config(["acme"])
    home = Path(os.environ["WORK_SUMMARY_HOME"])
    cfg = json.loads((home / "config.json").read_text(encoding="utf-8"))
    cfg["clients"]["fabrikam"] = dict(cfg["clients"]["woodgrove"])
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    assert run_script("auth.py", "status").stdout.splitlines().count("acme: no token") == 1


def test_usage_errors(run_script):
    assert run_script("auth.py").returncode == 2
    assert run_script("auth.py", "bitbucket").returncode == 2
    assert run_script("auth.py", "bitbucket", "set-token").returncode == 2
