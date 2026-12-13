import json
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import keyring
import pytest

import ws.sources.bitbucket as bitbucket
from ws import remotes
from ws.items import item_from_dict
from ws.period import resolve_period
from ws.sources import CONFIGURED, READERS
from ws.sources.base import RunContext, SourceUnavailable, TargetUnavailable
from ws.sources.bitbucket import bb_pr_to_items, fetch_all

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "bitbucket"
TORONTO = ZoneInfo("America/Toronto")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
PERIOD = resolve_period(
    None, start=date(2026, 12, 7), end=date(2026, 12, 11), tz=TORONTO,
    work_week=["mon", "tue", "wed", "thu", "fri"], now=NOW,
)
ME = "557058:me-id"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def activity(name="activity.json"):
    return load(name)["values"]


def test_items_from_activity():
    items = bb_pr_to_items(load("pr.json"), activity(), ME, "portal", "vigilix")
    by_kind = sorted(i.kind for i in items)
    assert by_kind == ["pull_request", "review"]
    pr = next(i for i in items if i.kind == "pull_request")
    assert pr.id == "bitbucket:vigilix:portal:pr:17"
    assert pr.title == "Add audit log for PMNV-90"
    assert pr.refs == ["PMNV-90"]
    assert pr.link == "https://bitbucket.org/acme/portal/pull-requests/17"
    assert pr.project == "portal" and pr.client == "vigilix" and pr.source == "bitbucket"
    assert pr.start == "2026-12-08T13:00:12.345678+00:00"
    assert pr.detail == "state: open"
    review = next(i for i in items if i.kind == "review")
    assert review.id == "bitbucket:vigilix:portal:pr:17:approval"
    assert review.title == "Approved PR #17: Add audit log for PMNV-90"
    assert review.detail == "approved"
    assert review.start == "2026-12-09T09:30:00.123456+00:00"
    # the other user's comment and approval are left out
    assert not any("separate table" in i.detail or "301" in i.id for i in items)
    for item in items:
        item_from_dict(json.loads(json.dumps(item.__dict__)))


def test_pull_request_item_only_for_my_own_prs():
    pr = load("pr.json")
    pr["author"] = {"account_id": "557058:other-id"}
    items = bb_pr_to_items(pr, activity(), ME, "portal", "vigilix")
    assert [i.kind for i in items] == ["review"]


def test_my_comments_in_period_only():
    items = bb_pr_to_items(
        load("pr.json"), activity("activity_comments.json"), ME, "portal", "vigilix", period=PERIOD
    )
    comments = [i for i in items if i.kind == "review"]
    assert [i.id for i in comments] == ["bitbucket:vigilix:portal:pr:17:comment:302"]  # not deleted, not old
    assert comments[0].detail.startswith("comment: src/audit.py: Because audits need retention")
    assert comments[0].refs == ["PMNV-90"]
    assert comments[0].link.endswith("#comment-302")
    assert comments[0].title == "Review comment on PR #17: Add audit log for PMNV-90"


def test_period_filters_the_pull_request_itself():
    pr = dict(load("pr.json"), created_on="2026-11-01T10:00:00.000000+00:00")
    items = bb_pr_to_items(pr, activity(), ME, "portal", "vigilix", period=PERIOD)
    assert [i.kind for i in items] == ["review"]


def test_fetch_all_follows_next():
    pages = {
        "https://api.bitbucket.org/2.0/x": {"values": [1, 2], "next": "https://api.bitbucket.org/2.0/x?page=2"},
        "https://api.bitbucket.org/2.0/x?page=2": {"values": [3]},
    }
    seen = []

    def get(url, params=None):
        seen.append((url, params))
        return pages[url]

    assert fetch_all(get, "https://api.bitbucket.org/2.0/x", {"pagelen": 50}) == [1, 2, 3]
    assert seen[0][1] == {"pagelen": 50}
    assert seen[1][1] is None  # the next link already carries its query


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, status=200):
        self.status = status
        self.calls = []
        self.auth = None

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if self.status != 200:
            return FakeResponse({"error": {"message": "nope"}}, self.status)
        base = "https://api.bitbucket.org/2.0/"
        assert url.startswith(base)
        path = url[len(base):]
        if path == "user":
            return FakeResponse({"account_id": ME})
        if path == "repositories/acme/portal/pullrequests":
            return FakeResponse({"values": [load("pr.json")], "next": base + "repositories/acme/portal/pullrequests?page=2"})
        if path == "repositories/acme/portal/pullrequests?page=2":
            return FakeResponse({"values": [dict(load("pr.json"), id=18, title="Other", author={"account_id": "x"},
                                                 links={"html": {"href": "https://bitbucket.org/acme/portal/pull-requests/18"}})]})
        if path == "repositories/acme/portal/pullrequests/17/activity":
            return FakeResponse(load("activity.json"))
        if path == "repositories/acme/portal/pullrequests/18/activity":
            return FakeResponse({"values": []})
        raise AssertionError(f"unexpected request {url}")


def test_fetch_all_refuses_a_next_link_outside_the_api():
    pages = {
        "https://api.bitbucket.org/2.0/x": {"values": [1], "next": "https://evil.example.com/steal?page=2"},
    }
    seen = []

    def get(url, params=None):
        seen.append(url)
        return pages[url]

    with pytest.raises(bitbucket.BitbucketError):
        fetch_all(get, "https://api.bitbucket.org/2.0/x")
    assert seen == ["https://api.bitbucket.org/2.0/x"]  # the foreign link was never requested


def test_comment_detail_keeps_the_text_intact():
    activity = [{"comment": {
        "id": 9, "created_on": "2026-12-09T11:00:00.000000+00:00", "deleted": False,
        "content": {"raw": "is this right: "}, "user": {"account_id": ME},
    }}]
    (item,) = [i for i in bb_pr_to_items(load("pr.json"), activity, ME, "portal", "vigilix") if i.kind == "review"]
    assert item.detail == "comment: is this right:"  # whitespace collapsed; the colon is the author's


def make_repo(path, origin=None):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    if origin:
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)
    return path


def client_cfg(repos, workspaces=(("acme", "me@acme.com"),)):
    return {
        "repos": [{"name": n, "path": str(p)} for n, p in repos],
        "bitbucket": [{"workspace": w, "email": e} for w, e in workspaces],
    }


def test_registered_in_order():
    assert "bitbucket" in READERS and "bitbucket" in CONFIGURED
    names = list(READERS)
    assert names.index("github") < names.index("bitbucket")


def test_configured_is_a_bitbucket_entry():
    assert bitbucket.configured({"bitbucket": [{"workspace": "acme", "email": "a@b.c"}]}) is True
    assert bitbucket.configured({"bitbucket": []}) is False
    assert bitbucket.configured({}) is False


def test_missing_token_skips(tmp_path):
    repo = make_repo(tmp_path / "portal", "git@bitbucket.org:acme/portal.git")
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    # the fake keyring holds no bitbucket:acme entry
    assert keyring.get_password("work-summary", "bitbucket:acme") is None
    iterator = bitbucket.collect_bitbucket({}, "vigilix", client_cfg([("portal", repo)]), PERIOD, ctx)
    with pytest.raises(TargetUnavailable) as err:
        next(iterator)
    assert err.value.target == "portal"
    assert err.value.reason == "no Bitbucket token for acme; run auth.py bitbucket set-token acme"


def write_config(repo):
    home = Path(__import__("os").environ["WORK_SUMMARY_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "version": 1, "me": {"name": "Ahmed"}, "settings": {}, "audiences": {}, "targets": {}, "rules": [],
        "clients": {"vigilix": dict(
            client_cfg([("portal", repo)]), domains=[], timezone="America/Toronto",
            work_week=["mon", "tue", "wed", "thu", "fri"], author_emails=[],
        )},
    }
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


def test_missing_token_state_line(tmp_path, run_script):
    repo = make_repo(tmp_path / "portal", "git@bitbucket.org:acme/portal.git")
    write_config(repo)
    result = run_script("collect.py", "run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "bitbucket")
    assert result.returncode == 0, result.stderr
    assert (
        "skipped bitbucket vigilix portal - no Bitbucket token for acme; run auth.py bitbucket set-token acme"
        in result.stdout.splitlines()
    )


def test_unavailable_keychain_is_a_skipped_state_not_a_crash(tmp_path, monkeypatch, run_script):
    repo = make_repo(tmp_path / "portal", "git@bitbucket.org:acme/portal.git")
    write_config(repo)
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
    result = run_script("collect.py", "run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "bitbucket")
    assert result.returncode == 0, result.stderr
    (line,) = [ln for ln in result.stdout.splitlines() if ln.startswith("skipped bitbucket")]
    assert line.startswith("skipped bitbucket vigilix portal - the OS keychain is not available (")
    run_dir = Path(result.stdout.splitlines()[0][4:])
    states = json.loads((run_dir / "sources.json").read_text(encoding="utf-8"))
    assert [(s["source"], s["status"]) for s in states] == [("bitbucket", "skipped")]


def test_no_matching_origin_is_ok_with_no_items(tmp_path):
    github_repo = make_repo(tmp_path / "gh", "git@github.com:acme/portal.git")
    other_ws = make_repo(tmp_path / "other", "git@bitbucket.org:elsewhere/portal.git")
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    cfg = client_cfg([("gh", github_repo), ("other", other_ws)])
    assert list(bitbucket.collect_bitbucket({}, "vigilix", cfg, PERIOD, ctx)) == [("", [])]


def test_reader_with_fake_session(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "portal", "https://me@bitbucket.org/Acme/portal.git")
    keyring.set_password("work-summary", "bitbucket:acme", "tok")
    session = FakeSession()
    made = []

    def fake_make_session(email, token):
        made.append((email, token))
        return session

    monkeypatch.setattr(bitbucket, "make_session", fake_make_session)
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    results = list(bitbucket.collect_bitbucket({}, "vigilix", client_cfg([("portal", repo)]), PERIOD, ctx))
    assert made == [("me@acme.com", "tok")]
    assert [t for t, _ in results] == ["portal"]
    ids = sorted(i.id for i in results[0][1])
    assert ids == ["bitbucket:vigilix:portal:pr:17", "bitbucket:vigilix:portal:pr:17:approval"]
    pr_call = next(c for c in session.calls if c[0].endswith("/portal/pullrequests"))
    params = pr_call[1]
    assert params["q"] == "updated_on >= 2026-12-07T05:00:00.000000+00:00"
    assert params["state"] == ["OPEN", "MERGED", "DECLINED", "SUPERSEDED"]
    assert params["sort"] == "-updated_on"


def test_ssh_alias_origin_is_read_as_bitbucket(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "portal", "git@bb-work:acme/portal.git")
    keyring.set_password("work-summary", "bitbucket:acme", "tok")
    monkeypatch.setattr(bitbucket, "make_session", lambda email, token: FakeSession())
    real_run = subprocess.run

    def fake_run(cmd, **kw):
        if cmd[:2] == ["ssh", "-G"]:
            assert cmd[-1] == "bb-work"
            return subprocess.CompletedProcess(cmd, 0, stdout="user git\nhostname altssh.bitbucket.org\n", stderr="")
        return real_run(cmd, **kw)

    monkeypatch.setattr(remotes.subprocess, "run", fake_run)
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("git@bb-work:acme/portal.git") == ("bitbucket.org", "acme", "portal")
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    results = list(bitbucket.collect_bitbucket({}, "vigilix", client_cfg([("portal", repo)]), PERIOD, ctx))
    assert [t for t, _ in results] == ["portal"]
    assert len(results[0][1]) == 2


def test_two_config_repos_with_one_origin_are_read_once(tmp_path, monkeypatch):
    first = make_repo(tmp_path / "portal", "https://me@bitbucket.org/Acme/portal.git")
    twin = make_repo(tmp_path / "portal-copy", "git@bitbucket.org:acme/PORTAL.git")
    keyring.set_password("work-summary", "bitbucket:acme", "tok")
    session = FakeSession()
    monkeypatch.setattr(bitbucket, "make_session", lambda email, token: session)
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    results = list(bitbucket.collect_bitbucket({}, "vigilix", client_cfg([("portal", first), ("copy", twin)]), PERIOD, ctx))
    assert [t for t, _ in results] == ["portal"]
    assert len(results[0][1]) == 2  # the items are not doubled


SECRET = "s3cr3t-tok"


def test_rejected_token_is_a_target_problem(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "portal", "git@bitbucket.org:acme/portal.git")
    keyring.set_password("work-summary", "bitbucket:acme", SECRET)
    monkeypatch.setattr(bitbucket, "make_session", lambda email, token: FakeSession(status=401))
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    iterator = bitbucket.collect_bitbucket({}, "vigilix", client_cfg([("portal", repo)]), PERIOD, ctx)
    with pytest.raises(TargetUnavailable) as err:
        next(iterator)
    assert "401" in err.value.reason and "token" in err.value.reason
    for text in (err.value.reason, str(err.value), repr(err.value), err.value.target):
        assert SECRET not in text  # never echoes the secret
