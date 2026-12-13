import json
import os
from pathlib import Path

import pytest

import config as config_script
from gitrepo import ME, git, init
from ws import graph_auth, keychain
from ws.cli import RuntimeFailure, UsageError
from ws.graph_client import GraphClient
from ws.sources import CONFIGURED, ORDER, PROBES, bitbucket, github, outlook_com
from ws.sources.base import SourceState, SourceUnavailable, TargetUnavailable, state_line

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
MON_FRI = ["mon", "tue", "wed", "thu", "fri"]


def client_cfg(**fields):
    cfg = {
        "domains": ["woodgrove.com"], "timezone": "America/Toronto", "work_week": MON_FRI,
        "author_emails": [ME], "repos": [], "mailboxes": [], "jira": [], "bitbucket": [],
        "transcript_folders": [],
    }
    cfg.update(fields)
    return cfg


def write_config(clients, **settings):
    home = Path(os.environ["WORK_SUMMARY_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "version": 1, "me": {"name": "Alex"}, "settings": settings, "audiences": {}, "targets": {},
        "rules": [], "clients": clients,
    }
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


def mailbox(name, backend, address="alex.morgan@woodgrove.com", **kw):
    return {"name": name, "address": address, "backend": backend, "folders": ["Inbox"],
            "teams": False, "calendar": True, **kw}


def check(capsys, argv=("check",)):
    code = config_script.main(list(argv))
    return code, capsys.readouterr().out.splitlines()


# --- check, end to end ----------------------------------------------------------------------


def test_check_mixed(tmp_path, run_script):
    repo = init(tmp_path / "portal")
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    notes = tmp_path / "notes"
    notes.mkdir()
    write_config({"woodgrove": client_cfg(
        repos=[{"name": "portal", "path": str(repo)}, {"name": "plain", "path": str(plain)}],
        bitbucket=[{"workspace": "acme", "email": ME}],
        transcript_folders=[str(notes)],
    )})
    result = run_script("config.py", "check")
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "ok git woodgrove portal 0 items" in lines
    assert "skipped git woodgrove plain - not a git repo" in lines
    assert ("skipped bitbucket woodgrove acme - no Bitbucket token for acme; "
            "run auth.py bitbucket set-token acme") in lines
    assert f"ok transcripts woodgrove {notes} 0 items" in lines
    for source in ("github", "outlook-desktop", "graph"):
        assert f"skipped {source} woodgrove - not configured" in lines
    assert lines[-1] == "2 ready, 2 skipped, 3 not configured"
    # Order follows the fixed source order.
    sources = [ln.split()[1] for ln in lines[:-1]]
    assert sources == sorted(sources, key=ORDER.index)


def test_check_bitbucket_token_present(tmp_path, capsys):
    keychain.set_secret(keychain.secret_name("bitbucket", "acme"), "tok")
    write_config({"woodgrove": client_cfg(bitbucket=[{"workspace": "acme", "email": ME}])})
    code, lines = check(capsys)
    assert code == 0
    assert "ok bitbucket woodgrove acme 0 items" in lines
    assert lines[-1] == "1 ready, 0 skipped, 5 not configured"


def test_check_bitbucket_keychain_unavailable(tmp_path, capsys, monkeypatch):
    def fail(name):
        raise keychain.KeychainUnavailable("the OS keychain is not available (boom)")

    monkeypatch.setattr(bitbucket, "get_secret", fail)
    write_config({"woodgrove": client_cfg(bitbucket=[{"workspace": "acme", "email": ME}])})
    code, lines = check(capsys)
    assert code == 0
    assert "skipped bitbucket woodgrove acme - the OS keychain is not available (boom)" in lines


def test_check_never_calls_probe_when_not_configured(tmp_path, capsys, monkeypatch):
    repo = init(tmp_path / "portal")  # no origin: github is not configured
    write_config({"woodgrove": client_cfg(repos=[{"name": "portal", "path": str(repo)}])})

    def boom(*args, **kwargs):
        raise AssertionError("a probe ran for a source that is not configured")

    monkeypatch.setattr(github, "run_gh", boom)
    monkeypatch.setattr(outlook_com, "open_namespace", boom)
    monkeypatch.setattr(graph_auth, "is_signed_in", boom)
    monkeypatch.setitem(PROBES, "github", boom)
    code, lines = check(capsys)
    assert code == 0
    assert "skipped github woodgrove - not configured" in lines
    assert lines[-1] == "1 ready, 0 skipped, 5 not configured"


def test_probes_follow_the_source_order():
    assert list(PROBES) == list(ORDER)
    assert list(CONFIGURED) == list(ORDER)


def test_check_without_clients(capsys):
    write_config({})
    code, lines = check(capsys)
    assert code == 0
    assert lines == ["0 ready, 0 skipped, 0 not configured"]


# --- the probes -----------------------------------------------------------------------------


def test_git_probe_reasons(tmp_path):
    repo = init(tmp_path / "portal")
    cfg = client_cfg(repos=[
        {"name": "portal", "path": str(repo)},
        {"name": "gone", "path": str(tmp_path / "gone")},
    ])
    states = PROBES["git"]({}, "woodgrove", cfg)
    assert states == [
        SourceState("git", "woodgrove", "portal", "ok", 0, None),
        SourceState("git", "woodgrove", "gone", "skipped", 0, f"path not found: {tmp_path / 'gone'}"),
    ]


def test_git_probe_without_author_emails(tmp_path):
    repo = init(tmp_path / "portal")
    cfg = client_cfg(repos=[{"name": "portal", "path": str(repo)}], author_emails=[])
    assert PROBES["git"]({}, "woodgrove", cfg) == [
        SourceState("git", "woodgrove", "", "skipped", 0, "no author emails configured")
    ]


def test_git_probe_empty_repo_is_ready(tmp_path):
    repo = init(tmp_path / "empty")
    cfg = client_cfg(repos=[{"name": "empty", "path": str(repo)}])
    assert PROBES["git"]({}, "woodgrove", cfg)[0].status == "ok"


def github_client(tmp_path):
    repo = init(tmp_path / "portal")
    git(repo, "remote", "add", "origin", "git@github.com:acme/portal.git")
    return client_cfg(repos=[{"name": "portal", "path": str(repo)}])


def test_github_probe_runs_auth_status_only(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(github.shutil, "which", lambda name: "gh")
    monkeypatch.setattr(github, "run_gh", lambda args: calls.append(args) or "")
    states = PROBES["github"]({}, "woodgrove", github_client(tmp_path))
    assert calls == [["auth", "status", "--hostname", "github.com"]]
    assert states == [SourceState("github", "woodgrove", "portal", "ok", 0, None)]


def test_github_probe_not_signed_in(tmp_path, monkeypatch):
    def fail(args):
        raise github.GhError("not logged in")

    monkeypatch.setattr(github.shutil, "which", lambda name: "gh")
    monkeypatch.setattr(github, "run_gh", fail)
    assert PROBES["github"]({}, "woodgrove", github_client(tmp_path)) == [
        SourceState("github", "woodgrove", "", "skipped", 0, "gh not signed in")
    ]


def test_github_probe_gh_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda name: None)
    assert PROBES["github"]({}, "woodgrove", github_client(tmp_path)) == [
        SourceState("github", "woodgrove", "", "skipped", 0, "gh not installed")
    ]


def test_bitbucket_probe_one_state_per_workspace(monkeypatch):
    keychain.set_secret(keychain.secret_name("bitbucket", "acme"), "tok")
    cfg = client_cfg(bitbucket=[{"workspace": "acme", "email": ME}, {"workspace": "other", "email": ME}])
    assert PROBES["bitbucket"]({}, "woodgrove", cfg) == [
        SourceState("bitbucket", "woodgrove", "acme", "ok", 0, None),
        SourceState("bitbucket", "woodgrove", "other", "skipped", 0,
                    "no Bitbucket token for other; run auth.py bitbucket set-token other"),
    ]


def test_outlook_probe_ready(monkeypatch):
    class Account:
        SmtpAddress = "Alex.Morgan@Woodgrove.com"

    class Namespace:
        Accounts = [Account()]

    monkeypatch.setattr(outlook_com, "open_namespace", lambda: Namespace())
    cfg = client_cfg(mailboxes=[
        mailbox("alex", "outlook-desktop"),
        mailbox("other", "outlook-desktop", address="nobody@woodgrove.com"),
        mailbox("cloud", "graph"),
    ])
    assert PROBES["outlook-desktop"]({}, "woodgrove", cfg) == [
        SourceState("outlook-desktop", "woodgrove", "alex", "ok", 0, None),
        SourceState("outlook-desktop", "woodgrove", "other", "skipped", 0, "account nobody@woodgrove.com not in Outlook"),
    ]


def test_outlook_probe_unavailable(monkeypatch):
    def fail():
        raise SourceUnavailable("pywin32 not installed")

    monkeypatch.setattr(outlook_com, "open_namespace", fail)
    cfg = client_cfg(mailboxes=[mailbox("alex", "outlook-desktop")])
    assert PROBES["outlook-desktop"]({}, "woodgrove", cfg) == [
        SourceState("outlook-desktop", "woodgrove", "", "skipped", 0, "pywin32 not installed")
    ]


def test_graph_probe_uses_the_cache_only(monkeypatch):
    seen = []

    def signed_in(mb, plain):
        seen.append((mb["name"], plain))
        return mb["name"] == "alex"

    monkeypatch.setattr(graph_auth, "is_signed_in", signed_in)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mb, plain: "encrypted")
    monkeypatch.setattr(graph_auth, "silent_token", lambda *a: pytest.fail("a token was requested"))
    cfg = client_cfg(mailboxes=[mailbox("alex", "graph"), mailbox("second", "graph", address="s@woodgrove.com")])
    states = PROBES["graph"]({"settings": {"allow_plaintext_token_cache": True}}, "woodgrove", cfg)
    assert seen == [("alex", True), ("second", True)]
    assert states == [
        SourceState("graph", "woodgrove", "alex", "ok", 0, None),
        SourceState("graph", "woodgrove", "second", "skipped", 0, "not signed in; run auth.py login second"),
    ]


def test_transcripts_probe(tmp_path):
    notes = tmp_path / "notes"
    notes.mkdir()
    cfg = client_cfg(transcript_folders=[str(notes), str(tmp_path / "gone")])
    assert PROBES["transcripts"]({}, "woodgrove", cfg) == [
        SourceState("transcripts", "woodgrove", str(notes), "ok", 0, None),
        SourceState("transcripts", "woodgrove", str(tmp_path / "gone"), "skipped", 0, "folder not found"),
    ]


def test_state_line_is_shared_with_collect():
    import collect

    assert collect.state_line is state_line
    assert state_line(SourceState("git", "c", "r", "ok", 0)) == "ok git c r 0 items"


# --- mailbox folders ------------------------------------------------------------------------


def test_folders_m365_connector(run_script):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("cloud", "m365-connector")])})
    result = run_script("config.py", "mailbox", "folders", "cloud")
    assert result.returncode == 1
    assert "list folders through the connector" in result.stderr


def test_folders_unknown_mailbox_lists_names(run_script):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("alex", "graph"), mailbox("desk", "outlook-desktop")])})
    result = run_script("config.py", "mailbox", "folders", "nope")
    assert result.returncode == 2
    assert "alex" in result.stderr and "desk" in result.stderr


FOLDER_TREE = json.loads((FIXTURES / "graph" / "folders.json").read_text(encoding="utf-8"))["value"]


def _find(folders, folder_id):
    for folder in folders:
        if folder["id"] == folder_id:
            return folder
        found = _find(folder["childFolders"], folder_id)
        if found:
            return found
    return None


def test_folders_graph(capsys, monkeypatch):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("alex", "graph")])})
    tokens = []

    def silent(mb, plain):
        tokens.append(mb["name"])
        return "tok"

    def pages(self, url, params=None):
        if url == "/me/mailFolders":
            yield from FOLDER_TREE
        elif url.endswith("/childFolders"):
            yield from _find(FOLDER_TREE, url.split("/")[3])["childFolders"]
        else:
            raise AssertionError(f"unexpected pages {url}")

    monkeypatch.setattr(graph_auth, "silent_token", silent)
    monkeypatch.setattr(GraphClient, "pages", pages)
    code, lines = check(capsys, ("mailbox", "folders", "alex"))
    assert code == 0
    assert lines == ["Inbox", "Inbox/Clients", "Inbox/Clients/Woodgrove", "Sent Items"]
    assert tokens == ["alex"]


def test_folders_graph_not_signed_in(monkeypatch):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("alex", "graph")])})
    monkeypatch.setattr(graph_auth, "silent_token", lambda mb, plain: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mb, plain: "encrypted")
    with pytest.raises(RuntimeFailure, match="not signed in; run auth.py login alex"):
        config_script.main(["mailbox", "folders", "alex"])


def test_folders_graph_without_a_token_cache(monkeypatch, capsys):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("alex", "graph")])})
    monkeypatch.setattr(graph_auth, "silent_token", lambda mb, plain: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mb, plain: "none")
    with pytest.raises(RuntimeFailure, match="collect with --sign-in"):
        config_script.main(["mailbox", "folders", "alex"])


def test_folders_graph_sign_in_uses_an_in_memory_token(monkeypatch, capsys):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("alex", "graph")])})
    monkeypatch.setattr(graph_auth, "silent_token", lambda mb, plain: None)
    monkeypatch.setattr(graph_auth, "token_store_kind", lambda mb, plain: "none")
    signed = []
    monkeypatch.setattr(graph_auth, "sign_in_for_session", lambda mb, **kw: signed.append(mb["name"]) or "session")

    def pages(self, url, params=None):
        if url == "/me/mailFolders":
            yield from FOLDER_TREE
        else:
            yield from _find(FOLDER_TREE, url.split("/")[3])["childFolders"]

    monkeypatch.setattr(GraphClient, "pages", pages)
    code, lines = check(capsys, ("mailbox", "folders", "alex", "--sign-in"))
    assert code == 0 and signed == ["alex"] and "Inbox" in lines


def test_sign_in_flag_belongs_to_mailbox_folders(monkeypatch):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("alex", "graph")])})
    with pytest.raises(UsageError, match="--sign-in"):
        config_script.main(["mailbox", "list", "--sign-in"])


def test_folders_outlook_desktop(capsys, monkeypatch):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("desk", "outlook-desktop")])})
    asked = []
    monkeypatch.setattr(outlook_com, "open_namespace", lambda: "NS")
    monkeypatch.setattr(outlook_com, "folder_paths", lambda ns, address: asked.append((ns, address)) or ["Inbox", "Sent Items"])
    code, lines = check(capsys, ("mailbox", "folders", "desk"))
    assert code == 0
    assert lines == ["Inbox", "Sent Items"]
    assert asked == [("NS", "alex.morgan@woodgrove.com")]


def test_folders_outlook_desktop_unavailable(monkeypatch):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("desk", "outlook-desktop")])})

    def fail():
        raise SourceUnavailable("not Windows")

    monkeypatch.setattr(outlook_com, "open_namespace", fail)
    with pytest.raises(RuntimeFailure, match="not Windows"):
        config_script.main(["mailbox", "folders", "desk"])


def test_folders_outlook_account_missing(monkeypatch):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("desk", "outlook-desktop")])})

    def missing(namespace, address):
        raise TargetUnavailable(address, f"account {address} not in Outlook")

    monkeypatch.setattr(outlook_com, "open_namespace", lambda: "NS")
    monkeypatch.setattr(outlook_com, "folder_paths", missing)
    with pytest.raises(RuntimeFailure, match="account alex.morgan@woodgrove.com not in Outlook"):
        config_script.main(["mailbox", "folders", "desk"])


def test_folders_usage(monkeypatch):
    write_config({"woodgrove": client_cfg(mailboxes=[mailbox("alex", "graph")])})
    with pytest.raises(UsageError):
        config_script.main(["mailbox", "folders"])
    with pytest.raises(UsageError):
        config_script.main(["repo", "folders", "x"])
