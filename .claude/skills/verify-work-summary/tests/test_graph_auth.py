import json
import os
import webbrowser
from pathlib import Path

import msal
import msal_extensions
import pytest

import auth
from ws import graph_auth
from ws.cli import run_main

MAILBOX = {
    "name": "ahmed", "address": "Ahmed.Assem@Flairstech.com", "backend": "graph",
    "folders": ["Sent Items", "Inbox"], "client_id": None, "teams": True, "calendar": True,
    "transcripts": False,
}
SECRET = "eyJ-SECRET-ACCESS-TOKEN"


def write_config(mailboxes, settings=None):
    home = Path(os.environ["WORK_SUMMARY_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "version": 1, "me": {"name": "Ahmed"}, "settings": settings or {}, "audiences": {}, "targets": {},
        "rules": [],
        "clients": {"flairstech": {
            "domains": [], "timezone": "America/Toronto", "work_week": ["mon", "tue", "wed", "thu", "fri"],
            "author_emails": [], "repos": [], "mailboxes": mailboxes,
        }},
    }
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


@pytest.fixture
def file_cache(monkeypatch):
    """A file persistence stands in for the encrypted store (DPAPI, Keychain, libsecret)."""
    monkeypatch.setattr(msal_extensions, "build_encrypted_persistence", lambda location: msal_extensions.FilePersistence(location))


class FakeApp:
    """Stands in for msal.PublicClientApplication; records how it was built and called."""

    instances = []
    interactive = {"access_token": SECRET}
    interactive_error = None
    flow = {"user_code": "ABCD1234", "message": "Open https://microsoft.com/devicelogin and enter ABCD1234"}
    device_result = {"access_token": SECRET}
    accounts = []
    silent = {"access_token": SECRET}

    def __init__(self, client_id, authority=None, token_cache=None, **kw):
        self.client_id, self.authority, self.token_cache = client_id, authority, token_cache
        self.calls = []
        FakeApp.instances.append(self)

    def acquire_token_interactive(self, scopes, **kw):
        self.calls.append(("interactive", list(scopes), kw))
        if FakeApp.interactive_error:
            raise FakeApp.interactive_error
        return FakeApp.interactive

    def initiate_device_flow(self, scopes=None):
        self.calls.append(("initiate", list(scopes)))
        return FakeApp.flow

    def acquire_token_by_device_flow(self, flow):
        self.calls.append(("device", flow))
        return FakeApp.device_result

    def get_accounts(self, username=None):
        return list(FakeApp.accounts)

    def acquire_token_silent(self, scopes, account=None):
        self.calls.append(("silent", list(scopes), account))
        return FakeApp.silent


@pytest.fixture
def fake_app(monkeypatch, file_cache):
    FakeApp.instances = []
    FakeApp.interactive = {"access_token": SECRET}
    FakeApp.interactive_error = None
    FakeApp.flow = {"user_code": "ABCD1234", "message": "Open https://microsoft.com/devicelogin and enter ABCD1234"}
    FakeApp.device_result = {"access_token": SECRET}
    FakeApp.accounts = []
    FakeApp.silent = {"access_token": SECRET}
    monkeypatch.setattr(msal, "PublicClientApplication", FakeApp)
    return FakeApp


def test_scopes_for():
    assert graph_auth.scopes_for({"teams": False, "transcripts": False}) == ["Mail.Read", "Calendars.Read"]
    assert graph_auth.scopes_for({"teams": True}) == ["Mail.Read", "Calendars.Read", "Chat.Read"]
    assert graph_auth.scopes_for({}) == ["Mail.Read", "Calendars.Read", "Chat.Read"]  # teams defaults on
    scopes = graph_auth.scopes_for({"teams": False, "transcripts": True})
    assert "OnlineMeetings.Read" in scopes and "OnlineMeetingTranscript.Read.All" in scopes
    assert "Chat.Read" not in scopes


def test_authority_for():
    assert graph_auth.authority_for("Ahmed@Flairstech.com") == "https://login.microsoftonline.com/flairstech.com"
    assert "common" not in graph_auth.authority_for("a@b.co")
    with pytest.raises(graph_auth.GraphAuthError):
        graph_auth.authority_for("not-an-address")


def test_default_client_id():
    assert graph_auth.DEFAULT_CLIENT_ID == "14d82eec-204b-4c2f-b7e8-296a70dab67e"


@pytest.mark.parametrize("result, expected", [
    ({"error_description": "AADSTS65001: The user or administrator has not consented"},
     "admin consent required (see references/admin-consent-request.md)"),
    ({"error_description": "AADSTS90094: The grant requires admin permission"},
     "admin consent required (see references/admin-consent-request.md)"),
    ({"error": "invalid_grant", "error_codes": [65001], "error_description": ""},
     "admin consent required (see references/admin-consent-request.md)"),
    ({"error_description": "AADSTS50105: Your administrator has configured the application to block users"},
     "this app is blocked for your account in your tenant; set a client_id"),
    ({"error_description": "AADSTS50199: Device code is not allowed"},
     "device code sign-in blocked; use interactive sign-in"),
    ({"error_description": "AADSTS530033: Device code flow is blocked"},
     "device code sign-in blocked; use interactive sign-in"),
    ({"error_description": "AADSTS700016: Application not found in the directory\r\nTrace ID: abc\r\nCorrelation ID: def"},
     "AADSTS700016: Application not found in the directory"),
    ({"error": "access_denied"}, "access_denied"),
    ({}, "sign-in failed"),
])
def test_classify_auth_error(result, expected):
    assert graph_auth.classify_auth_error(result) == expected


def test_classify_names_the_tenant():
    text = graph_auth.classify_auth_error({"error_description": "AADSTS50105: blocked"}, "flairstech.com")
    assert text == "this app is blocked for your account in flairstech.com; set a client_id"


def test_no_plaintext_without_optin(monkeypatch):
    def broken(location):
        raise RuntimeError("no libsecret")

    monkeypatch.setattr(msal_extensions, "build_encrypted_persistence", broken)
    cache, kind = graph_auth._open_cache(MAILBOX, allow_plaintext=False)
    assert (cache, kind) == (None, "none")
    assert not graph_auth.cache_path(MAILBOX).exists()
    cache, kind = graph_auth._open_cache(MAILBOX, allow_plaintext=True)
    assert kind == "plaintext" and cache is not None


def test_unreachable_store_counts_as_unavailable(monkeypatch):
    """A store that builds but fails to load (no D-Bus, locked keychain) is not used silently."""

    class Locked:
        def load(self):
            raise OSError("keychain locked")

    monkeypatch.setattr(msal_extensions, "build_encrypted_persistence", lambda location: Locked())
    assert graph_auth._open_cache(MAILBOX, False) == (None, "none")


def test_build_app_uses_tenant_and_client_id(fake_app):
    app, kind = graph_auth.build_app(MAILBOX, False)
    assert kind == "encrypted"
    assert app.authority == "https://login.microsoftonline.com/flairstech.com"
    assert app.client_id == graph_auth.DEFAULT_CLIENT_ID
    app, _ = graph_auth.build_app({**MAILBOX, "client_id": "my-app-id"}, False)
    assert app.client_id == "my-app-id"


def test_cache_path_is_per_mailbox(tmp_path):
    path = graph_auth.cache_path(MAILBOX)
    assert path == Path(os.environ["WORK_SUMMARY_HOME"]) / "tokens" / "ahmed.bin"
    assert graph_auth.cache_path({"name": "a/b:c"}).name == "a_b_c.bin"


def test_login_interactive(fake_app):
    announced = []
    kind = graph_auth.login(MAILBOX, False, False, announce=announced.append)
    assert kind == "encrypted"
    app = fake_app.instances[-1]
    assert app.calls == [("interactive", ["Mail.Read", "Calendars.Read", "Chat.Read"], {"login_hint": MAILBOX["address"]})]
    assert any("browser" in line for line in announced)
    assert SECRET not in "".join(announced)


@pytest.mark.parametrize("error", [webbrowser.Error("could not locate runnable browser"), OSError("no display")])
def test_login_falls_back_to_device_code_without_a_browser(fake_app, error):
    fake_app.interactive_error = error
    announced = []
    assert graph_auth.login(MAILBOX, False, False, announce=announced.append) == "encrypted"
    steps = [call[0] for call in fake_app.instances[-1].calls]
    assert steps == ["interactive", "initiate", "device"]
    assert any("ABCD1234" in line for line in announced)
    assert any(type(error).__name__ in line and "device code" in line for line in announced)  # says why


def test_a_network_error_does_not_trigger_the_device_code_flow(fake_app):
    import requests

    for error in (requests.ConnectionError("network down"), ConnectionResetError("reset"), TimeoutError("slow")):
        fake_app.interactive_error = error
        with pytest.raises(type(error)):
            graph_auth.login(MAILBOX, False, False, announce=lambda line: None)
        assert [c[0] for c in fake_app.instances[-1].calls] == ["interactive"]  # no device flow


def test_login_does_not_hide_other_errors_as_a_missing_browser(fake_app):
    fake_app.interactive_error = ValueError("bad scope")
    with pytest.raises(ValueError, match="bad scope"):
        graph_auth.login(MAILBOX, False, False, announce=lambda line: None)
    assert [call[0] for call in fake_app.instances[-1].calls] == ["interactive"]  # no device flow


def test_login_warns_before_the_browser_when_the_sign_in_will_not_persist(monkeypatch, fake_app):
    def broken(location):
        raise RuntimeError("no store")

    monkeypatch.setattr(msal_extensions, "build_encrypted_persistence", broken)
    seen = []

    def announce(line):
        seen.append((line, list(fake_app.instances[-1].calls)))

    assert graph_auth.login(MAILBOX, False, False, announce=announce) == "none"
    warning, calls_then = seen[0]
    assert calls_then == []  # before the browser opens
    assert warning.startswith("WARNING:")
    assert "will not persist" in warning and "allow_plaintext_token_cache" in warning and "keyring" in warning


def test_login_does_not_warn_when_the_cache_persists(fake_app):
    announced = []
    graph_auth.login(MAILBOX, False, False, announce=announced.append)
    assert not any("persist" in line for line in announced)


def broken_store(monkeypatch):
    def broken(location):
        raise RuntimeError("no store")

    monkeypatch.setattr(msal_extensions, "build_encrypted_persistence", broken)


def test_token_store_kind(monkeypatch, file_cache):
    assert graph_auth.token_store_kind(MAILBOX, False) == "encrypted"
    broken_store(monkeypatch)
    assert graph_auth.token_store_kind(MAILBOX, False) == "none"
    assert graph_auth.token_store_kind(MAILBOX, True) == "plaintext"


def test_session_sign_in_keeps_the_token_in_memory_only(monkeypatch, fake_app, tmp_path):
    broken_store(monkeypatch)
    fake_app.accounts = [{"username": "ahmed.assem@flairstech.com", "home_account_id": "1"}]  # msal caches it
    announced = []
    token = graph_auth.sign_in_for_session(MAILBOX, announce=announced.append)
    assert token == SECRET
    app = fake_app.instances[-1]
    assert isinstance(app.token_cache, msal.TokenCache)  # a plain in-memory cache, no persistence
    assert app.authority == "https://login.microsoftonline.com/flairstech.com"
    assert [c[0] for c in app.calls] == ["interactive"]
    assert any("browser" in line for line in announced) and SECRET not in "".join(announced)
    # nothing reaches the disk: no token file anywhere under the home, no secret in any file
    home = Path(os.environ["WORK_SUMMARY_HOME"])
    assert not graph_auth.cache_path(MAILBOX).exists()
    assert not [p for p in home.rglob("*") if p.is_file() and SECRET in p.read_text(errors="ignore")]
    # the second call in this process reuses the app: no second sign-in
    assert graph_auth.sign_in_for_session(MAILBOX, announce=announced.append) == SECRET
    assert len(fake_app.instances) == 1


def test_a_session_token_is_refreshed_through_the_in_memory_app_when_it_expires(fake_app):
    fake_app.accounts = [{"username": "ahmed.assem@flairstech.com", "home_account_id": "1"}]
    assert graph_auth.sign_in_for_session(MAILBOX, announce=lambda line: None) == SECRET
    app = fake_app.instances[-1]
    fake_app.silent = {"access_token": "FRESH-TOKEN"}  # the first token has expired; msal refreshes it
    assert graph_auth.session_token(MAILBOX) == "FRESH-TOKEN"
    assert graph_auth.sign_in_for_session(MAILBOX) == "FRESH-TOKEN"  # a later batch gets the fresh one too
    silent = [c for c in app.calls if c[0] == "silent"]
    assert len(silent) == 2 and silent[0][1] == graph_auth.scopes_for(MAILBOX)
    assert len(fake_app.instances) == 1 and [c[0] for c in app.calls].count("interactive") == 1  # never asks again
    assert isinstance(app.token_cache, msal.TokenCache)
    assert not graph_auth.cache_path(MAILBOX).exists()


def test_a_session_whose_refresh_fails_says_so(fake_app):
    fake_app.accounts = [{"username": "ahmed.assem@flairstech.com", "home_account_id": "1"}]
    graph_auth.sign_in_for_session(MAILBOX, announce=lambda line: None)
    fake_app.silent = {"error": "invalid_grant", "error_description": "AADSTS70043: token expired"}
    with pytest.raises(graph_auth.GraphAuthError, match="AADSTS70043"):
        graph_auth.session_token(MAILBOX)
    assert graph_auth.session_token({**MAILBOX, "name": "never-signed-in"}) is None


def test_session_sign_in_falls_back_to_the_device_code(fake_app):
    fake_app.interactive_error = webbrowser.Error("no browser")
    announced = []
    assert graph_auth.sign_in_for_session(MAILBOX, announce=announced.append) == SECRET
    assert [c[0] for c in fake_app.instances[-1].calls] == ["interactive", "initiate", "device"]
    assert any("ABCD1234" in line for line in announced)


def test_session_sign_in_device_code_flag_and_failure(fake_app):
    graph_auth.sign_in_for_session(MAILBOX, device_code=True, announce=lambda line: None)
    assert [c[0] for c in fake_app.instances[-1].calls] == ["initiate", "device"]
    graph_auth.SESSIONS.clear()
    fake_app.interactive = {"error_description": "AADSTS65001: consent"}
    with pytest.raises(graph_auth.GraphAuthError, match="admin consent required"):
        graph_auth.sign_in_for_session({**MAILBOX, "name": "other"}, announce=lambda line: None)
    assert "other" not in graph_auth.SESSIONS


def test_silent_token_opens_the_cache_once(fake_app, monkeypatch):
    opened = []
    real = graph_auth._open_cache

    def counting(*args, **kwargs):
        opened.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(graph_auth, "_open_cache", counting)
    monkeypatch.setattr(graph_auth, "_cached_accounts", lambda cache: [{"username": "x"}])
    fake_app.accounts = [{"username": "ahmed.assem@flairstech.com", "home_account_id": "1"}]
    assert graph_auth.silent_token(MAILBOX, False) == SECRET
    assert len(opened) == 1 and fake_app.instances[-1].token_cache is not None


def test_a_status_check_does_not_create_the_tokens_folder(file_cache, monkeypatch):
    tokens = graph_auth.cache_path(MAILBOX).parent
    assert not tokens.exists()
    assert graph_auth.is_signed_in(MAILBOX, False) is False
    assert graph_auth.silent_token(MAILBOX, False) is None
    assert graph_auth.token_store_kind(MAILBOX, False) == "encrypted"
    assert not tokens.exists()
    broken_store(monkeypatch)
    assert graph_auth.is_signed_in(MAILBOX, True) is False  # a plaintext store is not created by a look either
    assert not tokens.exists()


def test_login_creates_the_tokens_folder(fake_app):
    graph_auth.login(MAILBOX, False, False, announce=lambda line: None)
    assert graph_auth.cache_path(MAILBOX).parent.is_dir()


def test_is_signed_in_reports_a_broken_cache_instead_of_not_signed_in(monkeypatch):
    def broken(*args, **kwargs):
        raise graph_auth.GraphAuthError("cannot read the token cache of ahmed (OSError)")

    monkeypatch.setattr(graph_auth, "_open_cache", broken)
    with pytest.raises(graph_auth.GraphAuthError, match="cannot read the token cache"):
        graph_auth.is_signed_in(MAILBOX, False)


def test_status_shows_a_broken_cache_as_an_error(monkeypatch, capsys):
    write_config([MAILBOX])

    def broken(*args, **kwargs):
        raise graph_auth.GraphAuthError("cannot read the token cache of ahmed (OSError)")

    monkeypatch.setattr(graph_auth, "_open_cache", broken)
    assert run(["status"]) == 0
    assert capsys.readouterr().out == "ahmed: error: cannot read the token cache of ahmed (OSError)\n"


def test_a_probe_surfaces_a_broken_cache_as_an_error_state(monkeypatch):
    from ws.sources import graph as graph_source

    def broken(*args, **kwargs):
        raise graph_auth.GraphAuthError("cannot read the token cache of ahmed (OSError)")

    monkeypatch.setattr(graph_auth, "_open_cache", broken)
    (state,) = graph_source.probe({"settings": {}}, "c", {"mailboxes": [MAILBOX]})
    assert state.status == "skipped" and "sign-in check failed: cannot read the token cache" in state.reason


def test_precreate_private_file_is_owner_only(tmp_path):
    path = tmp_path / "tokens" / "ahmed.bin"
    graph_auth._precreate_private(path)
    assert path.is_file() and path.read_bytes() == b""
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    path.write_bytes(b"kept")
    graph_auth._precreate_private(path)  # an existing cache is never truncated
    assert path.read_bytes() == b"kept"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_plaintext_cache_is_owner_only_before_the_first_write(monkeypatch):
    broken_store(monkeypatch)
    graph_auth._open_cache(MAILBOX, True)
    path = graph_auth.cache_path(MAILBOX)
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700


def test_settings_and_mailbox_helpers():
    assert graph_auth.plaintext_allowed({"settings": {"allow_plaintext_token_cache": True}}) is True
    assert graph_auth.plaintext_allowed({"settings": {"allow_plaintext_token_cache": False}}) is False
    assert graph_auth.plaintext_allowed({"settings": {}}) is False and graph_auth.plaintext_allowed({}) is False
    desk = {**MAILBOX, "name": "desk", "backend": "outlook-desktop"}
    other = {**MAILBOX, "name": "other"}
    assert graph_auth.client_graph_mailboxes({"mailboxes": [MAILBOX, desk]}) == [MAILBOX]
    assert graph_auth.client_graph_mailboxes({}) == []
    cfg = {"clients": {"a": {"mailboxes": [MAILBOX, desk]}, "b": {"mailboxes": [other]}, "c": {}}}
    assert [m["name"] for m in graph_auth.graph_mailboxes(cfg)] == ["ahmed", "other"]


def test_login_device_code_flag_skips_the_browser(fake_app):
    graph_auth.login(MAILBOX, False, True, announce=lambda line: None)
    assert [c[0] for c in fake_app.instances[-1].calls] == ["initiate", "device"]


def test_login_failure_is_classified_and_hides_the_trace(fake_app):
    fake_app.interactive = {"error": "invalid_grant", "error_description": "AADSTS65001: consent\r\nTrace ID: 1234"}
    with pytest.raises(graph_auth.GraphAuthError) as info:
        graph_auth.login(MAILBOX, False, False, announce=lambda line: None)
    assert str(info.value) == "admin consent required (see references/admin-consent-request.md)"


def test_login_device_code_blocked(fake_app):
    fake_app.flow = {"error": "invalid_request", "error_description": "AADSTS530033: device code blocked"}
    with pytest.raises(graph_auth.GraphAuthError, match="device code sign-in blocked; use interactive sign-in"):
        graph_auth.login(MAILBOX, False, True, announce=lambda line: None)


def test_login_blocked_app_names_the_tenant(fake_app):
    fake_app.interactive = {"error_description": "AADSTS50105: blocked"}
    with pytest.raises(graph_auth.GraphAuthError, match="in flairstech.com; set a client_id"):
        graph_auth.login(MAILBOX, False, False, announce=lambda line: None)


def test_login_reports_a_plaintext_cache(monkeypatch, fake_app):
    def broken(location):
        raise RuntimeError("no store")

    monkeypatch.setattr(msal_extensions, "build_encrypted_persistence", broken)
    assert graph_auth.login(MAILBOX, True, False, announce=lambda line: None) == "plaintext"
    assert graph_auth.login(MAILBOX, False, False, announce=lambda line: None) == "none"


def test_silent_token_without_an_account_makes_no_network_call(fake_app, monkeypatch):
    monkeypatch.setattr(msal, "PublicClientApplication", lambda *a, **k: pytest.fail("must not contact the tenant"))
    assert graph_auth.silent_token(MAILBOX, False) is None


def test_silent_token_from_the_cache(fake_app, monkeypatch):
    monkeypatch.setattr(graph_auth, "_cached_accounts", lambda cache: [{"username": "x"}])
    fake_app.accounts = [{"username": "ahmed.assem@flairstech.com", "home_account_id": "1"}]
    assert graph_auth.silent_token(MAILBOX, False) == SECRET
    call = fake_app.instances[-1].calls[-1]
    assert call[0] == "silent" and call[2] == fake_app.accounts[0]
    fake_app.silent = {"error": "invalid_grant"}
    assert graph_auth.silent_token(MAILBOX, False) is None


def test_silent_token_with_an_alias_account_and_two_accounts(fake_app, monkeypatch):
    monkeypatch.setattr(graph_auth, "_cached_accounts", lambda cache: [{"username": "x"}])
    fake_app.accounts = [{"username": "ahmed@flairstech.onmicrosoft.com"}]
    assert graph_auth.silent_token(MAILBOX, False) == SECRET  # one account: the sign-in name may differ
    fake_app.accounts = [{"username": "a@x.com"}, {"username": "b@x.com"}]
    assert graph_auth.silent_token(MAILBOX, False) is None  # ambiguous


def test_is_signed_in_reads_the_cache_only(fake_app, monkeypatch):
    monkeypatch.setattr(msal, "PublicClientApplication", lambda *a, **k: pytest.fail("must not contact the tenant"))
    assert graph_auth.is_signed_in(MAILBOX, False) is False
    monkeypatch.setattr(graph_auth, "_cached_accounts", lambda cache: [{"username": "x"}])
    assert graph_auth.is_signed_in(MAILBOX, False) is True


def test_logout_removes_the_cache_file(file_cache):
    path = graph_auth.cache_path(MAILBOX)
    path.parent.mkdir(parents=True)
    path.write_text("{}", encoding="utf-8")
    assert graph_auth.logout(MAILBOX) is True
    assert not path.exists()
    assert graph_auth.logout(MAILBOX) is False


def run(argv):
    return run_main(auth.main, argv)


def test_cli_login_and_logout(monkeypatch, capsys, file_cache):
    write_config([MAILBOX])
    seen = {}

    def fake_login(mailbox, allow_plaintext, device_code, **kw):
        seen.update(mailbox=mailbox["name"], plaintext=allow_plaintext, device=device_code)
        return "encrypted"

    monkeypatch.setattr(graph_auth, "login", fake_login)
    assert run(["login", "ahmed"]) == 0
    assert capsys.readouterr().out == "signed in to Ahmed.Assem@Flairstech.com (token cache: encrypted)\n"
    assert seen == {"mailbox": "ahmed", "plaintext": False, "device": False}
    assert run(["login", "ahmed", "--device-code"]) == 0
    assert seen["device"] is True
    capsys.readouterr()
    assert run(["logout", "ahmed"]) == 0
    assert capsys.readouterr().out.strip() == "no stored sign-in for ahmed"


def test_cli_login_passes_the_plaintext_setting(monkeypatch, capsys):
    write_config([MAILBOX], {"allow_plaintext_token_cache": True})
    seen = {}
    monkeypatch.setattr(graph_auth, "login", lambda mb, plain, device, **kw: seen.setdefault("plain", plain) and "plaintext")
    assert run(["login", "ahmed"]) == 0
    assert seen["plain"] is True
    assert "(token cache: plaintext)" in capsys.readouterr().out


def test_cli_login_failure_exits_1(monkeypatch, capsys):
    write_config([MAILBOX])

    def failing(*a, **k):
        raise graph_auth.GraphAuthError("admin consent required (see references/admin-consent-request.md)")

    monkeypatch.setattr(graph_auth, "login", failing)
    assert run(["login", "ahmed"]) == 1
    captured = capsys.readouterr()
    assert captured.err == "ERROR: admin consent required (see references/admin-consent-request.md)\n"
    assert captured.out == ""


def test_cli_login_unknown_or_wrong_backend_is_a_usage_error(capsys):
    write_config([MAILBOX, {**MAILBOX, "name": "desk", "backend": "outlook-desktop"}])
    assert run(["login", "ghost"]) == 2
    assert "no mailbox named 'ghost'" in capsys.readouterr().err
    assert run(["login", "desk"]) == 2
    assert "outlook-desktop" in capsys.readouterr().err
    assert run(["logout", "desk"]) == 2


def test_status_lists_mailboxes(monkeypatch, capsys, file_cache):
    write_config([MAILBOX, {**MAILBOX, "name": "desk", "backend": "outlook-desktop"}])
    assert run(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == ["ahmed: not signed in"]  # the outlook-desktop mailbox is not listed


def test_status_says_how_to_sign_in_without_a_token_cache(monkeypatch, capsys):
    write_config([MAILBOX])
    broken_store(monkeypatch)
    assert run(["status"]) == 0
    line = capsys.readouterr().out.strip()
    assert line == f"ahmed: not signed in ({graph_auth.NO_CACHE_HELP})"
    assert "--sign-in" in line and "allow_plaintext_token_cache" in line


def test_status_keeps_the_bitbucket_lines(run_script):
    write_config([MAILBOX])
    cfg_path = Path(os.environ["WORK_SUMMARY_HOME"]) / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["clients"]["flairstech"]["bitbucket"] = [{"workspace": "acme", "email": "me@acme.com"}]
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    lines = run_script("auth.py", "status").stdout.splitlines()
    assert lines[0] == "acme: no token" and lines[1].startswith("ahmed: not signed in") and len(lines) == 2


def test_status_says_signed_in_when_the_cache_has_an_account(run_script, monkeypatch, capsys):
    write_config([MAILBOX])
    monkeypatch.setattr(graph_auth, "_cached_accounts", lambda cache: [{"username": "x"}])
    assert run(["status"]) == 0
    assert capsys.readouterr().out == "ahmed: signed in\n"


def test_a_real_msal_cache_file_is_read_and_removed(file_cache):
    path = graph_auth.cache_path(MAILBOX)
    path.parent.mkdir(parents=True)
    account = {
        "home_account_id": "1.2", "environment": "login.microsoftonline.com", "realm": "t",
        "local_account_id": "1", "username": "ahmed.assem@flairstech.com", "authority_type": "MSSTS",
    }
    path.write_text(json.dumps({"Account": {"1.2-login.microsoftonline.com-t": account}}), encoding="utf-8")
    assert graph_auth.is_signed_in(MAILBOX, False) is True
    assert graph_auth.logout(MAILBOX) is True
    assert graph_auth.is_signed_in(MAILBOX, False) is False
