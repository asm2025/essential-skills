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
    items = bb_pr_to_items(load("pr.json"), activity(), ME, "portal", "woodgrove")
    by_kind = sorted(i.kind for i in items)
    assert by_kind == ["pull_request", "review"]
    pr = next(i for i in items if i.kind == "pull_request")
    assert pr.id == "bitbucket:woodgrove:portal:pr:17"
    assert pr.title == "Add audit log for PMNV-90"
    assert pr.refs == ["PMNV-90"]
    assert pr.link == "https://bitbucket.org/acme/portal/pull-requests/17"
    assert pr.project == "portal" and pr.client == "woodgrove" and pr.source == "bitbucket"
    assert pr.start == "2026-12-08T13:00:12.345678+00:00"
    assert pr.detail == "state: open"
    review = next(i for i in items if i.kind == "review")
    assert review.id == "bitbucket:woodgrove:portal:pr:17:approval"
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
    items = bb_pr_to_items(pr, activity(), ME, "portal", "woodgrove")
    assert [i.kind for i in items] == ["review"]


def test_my_comments_in_period_only():
    items = bb_pr_to_items(
        load("pr.json"), activity("activity_comments.json"), ME, "portal", "woodgrove", period=PERIOD
    )
    comments = [i for i in items if i.kind == "review"]
    assert [i.id for i in comments] == ["bitbucket:woodgrove:portal:pr:17:comment:302"]  # not deleted, not old
    assert comments[0].detail.startswith("comment: src/audit.py: Because audits need retention")
    assert comments[0].refs == ["PMNV-90"]
    assert comments[0].link.endswith("#comment-302")
    assert comments[0].title == "Review comment on PR #17: Add audit log for PMNV-90"


def test_period_filters_the_pull_request_itself():
    pr = dict(load("pr.json"), created_on="2026-11-01T10:00:00.000000+00:00")
    items = bb_pr_to_items(pr, activity(), ME, "portal", "woodgrove", period=PERIOD)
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
    def __init__(self, status=200, review=(), authored=(), ahead_status=200, full=()):
        self.status = status
        self.calls = []
        self.auth = None
        self.review = list(review)  # rows of the `reviewers.account_id` listing
        self.authored = list(authored)  # rows of the `author.account_id` listing
        self.ahead_status = ahead_status  # the HTTP status of both ahead listings
        self.full = {pr["id"]: pr for pr in full}  # the pull requests `pullrequests/<id>` returns whole

    def ahead_queries(self):
        return [p["q"] for _, p in self.calls if p and "account_id" in p.get("q", "")]

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if self.status != 200:
            return FakeResponse({"error": {"message": "nope"}}, self.status)
        base = "https://api.bitbucket.org/2.0/"
        assert url.startswith(base)
        path = url[len(base):]
        q = (params or {}).get("q", "")
        if path == "repositories/acme/portal/pullrequests" and "account_id" in q:
            if self.ahead_status != 200:
                return FakeResponse({"error": {"message": "nope"}}, self.ahead_status)
            return FakeResponse({"values": self.review if "reviewers.account_id" in q else self.authored})
        if path.startswith("repositories/acme/portal/pullrequests/") and path.rsplit("/", 1)[-1].isdigit():
            number = int(path.rsplit("/", 1)[-1])
            if number in self.full:
                return FakeResponse(self.full[number])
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
    (item,) = [i for i in bb_pr_to_items(load("pr.json"), activity, ME, "portal", "woodgrove") if i.kind == "review"]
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
    iterator = bitbucket.collect_bitbucket({}, "woodgrove", client_cfg([("portal", repo)]), PERIOD, ctx)
    with pytest.raises(TargetUnavailable) as err:
        next(iterator)
    assert err.value.target == "portal"
    assert err.value.reason == "no Bitbucket token for acme; run auth.py bitbucket set-token acme"


def write_config(repo):
    home = Path(__import__("os").environ["WORK_SUMMARY_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "version": 1, "me": {"name": "Alex"}, "settings": {}, "audiences": {}, "targets": {}, "rules": [],
        "clients": {"woodgrove": dict(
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
        "skipped bitbucket woodgrove portal - no Bitbucket token for acme; run auth.py bitbucket set-token acme"
        in result.stdout.splitlines()
    )


def test_unavailable_keychain_is_a_skipped_state_not_a_crash(tmp_path, monkeypatch, run_script):
    repo = make_repo(tmp_path / "portal", "git@bitbucket.org:acme/portal.git")
    write_config(repo)
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
    result = run_script("collect.py", "run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "bitbucket")
    assert result.returncode == 0, result.stderr
    (line,) = [ln for ln in result.stdout.splitlines() if ln.startswith("skipped bitbucket")]
    assert line.startswith("skipped bitbucket woodgrove portal - the OS keychain is not available (")
    run_dir = Path(result.stdout.splitlines()[0][4:])
    states = json.loads((run_dir / "sources.json").read_text(encoding="utf-8"))
    assert [(s["source"], s["status"]) for s in states] == [("bitbucket", "skipped")]


def test_no_matching_origin_is_ok_with_no_items(tmp_path):
    github_repo = make_repo(tmp_path / "gh", "git@github.com:acme/portal.git")
    other_ws = make_repo(tmp_path / "other", "git@bitbucket.org:elsewhere/portal.git")
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    cfg = client_cfg([("gh", github_repo), ("other", other_ws)])
    assert list(bitbucket.collect_bitbucket({}, "woodgrove", cfg, PERIOD, ctx)) == [("", [])]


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
    results = list(bitbucket.collect_bitbucket({}, "woodgrove", client_cfg([("portal", repo)]), PERIOD, ctx))
    assert made == [("me@acme.com", "tok")]
    assert [t for t, _ in results] == ["portal"]
    ids = sorted(i.id for i in results[0][1])
    assert ids == ["bitbucket:woodgrove:portal:pr:17", "bitbucket:woodgrove:portal:pr:17:approval"]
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
    results = list(bitbucket.collect_bitbucket({}, "woodgrove", client_cfg([("portal", repo)]), PERIOD, ctx))
    assert [t for t, _ in results] == ["portal"]
    assert len(results[0][1]) == 2


def test_two_config_repos_with_one_origin_are_read_once(tmp_path, monkeypatch):
    first = make_repo(tmp_path / "portal", "https://me@bitbucket.org/Acme/portal.git")
    twin = make_repo(tmp_path / "portal-copy", "git@bitbucket.org:acme/PORTAL.git")
    keyring.set_password("work-summary", "bitbucket:acme", "tok")
    session = FakeSession()
    monkeypatch.setattr(bitbucket, "make_session", lambda email, token: session)
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    results = list(bitbucket.collect_bitbucket({}, "woodgrove", client_cfg([("portal", first), ("copy", twin)]), PERIOD, ctx))
    assert [t for t, _ in results] == ["portal"]
    assert len(results[0][1]) == 2  # the items are not doubled


SECRET = "s3cr3t-tok"


def test_rejected_token_is_a_target_problem(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "portal", "git@bitbucket.org:acme/portal.git")
    keyring.set_password("work-summary", "bitbucket:acme", SECRET)
    monkeypatch.setattr(bitbucket, "make_session", lambda email, token: FakeSession(status=401))
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    iterator = bitbucket.collect_bitbucket({}, "woodgrove", client_cfg([("portal", repo)]), PERIOD, ctx)
    with pytest.raises(TargetUnavailable) as err:
        next(iterator)
    assert "401" in err.value.reason and "token" in err.value.reason
    for text in (err.value.reason, str(err.value), repr(err.value), err.value.target):
        assert SECRET not in text  # never echoes the secret


def read_with(session, **kw):
    return bitbucket.read_repo("portal", "acme", "portal", "woodgrove", session, ME, PERIOD, now=NOW, **kw)


def ahead_rows(items):
    return {i.id: i for i in items if "upcoming" in i.flags}


def test_review_requested_pr_ahead():
    session = FakeSession(review=[load("pr_review_requested.json")])
    items = read_with(session)
    (item,) = ahead_rows(items).values()
    assert item.id == "bitbucket:woodgrove:portal:pr:21:review-requested"
    assert item.kind == "pull_request" and item.source == "bitbucket"
    assert item.title == "Review requested: PR #21: Rework retention job PMNV-95"
    assert item.detail == "state: open; review requested"
    assert item.start == NOW.isoformat() and item.end is None
    assert item.flags == ["upcoming"]
    assert item.link == "https://bitbucket.org/acme/portal/pull-requests/21"
    assert item.project == "portal" and item.client == "woodgrove"
    assert item.refs == ["PMNV-95"]
    item_from_dict(json.loads(json.dumps(item.__dict__)))


def test_review_already_approved_is_not_ahead():
    pr = load("pr_review_requested.json")
    pr["participants"][0].update(approved=True, state="approved")
    assert ahead_rows(read_with(FakeSession(review=[pr]))) == {}


def test_changes_requested_is_not_ahead():
    pr = load("pr_review_requested.json")
    pr["participants"][0].update(approved=False, state="changes_requested")
    assert ahead_rows(read_with(FakeSession(review=[pr]))) == {}


def test_review_row_without_participants_reads_the_pull_request_whole():
    # the collection may leave `participants` out (the API docs say it does by default)
    whole = load("pr_review_requested.json")
    row = {k: v for k, v in whole.items() if k != "participants"}
    session = FakeSession(review=[row], full=[whole])
    assert list(ahead_rows(read_with(session))) == ["bitbucket:woodgrove:portal:pr:21:review-requested"]
    approved = json.loads(json.dumps(whole))
    approved["participants"][0].update(approved=True, state="approved")
    assert ahead_rows(read_with(FakeSession(review=[row], full=[approved]))) == {}


def test_open_authored_pr_ahead_keeps_a_period_item():
    authored = load("pr_authored_open.json")
    session = FakeSession(authored=[authored, load("pr.json")])  # 17 is also in the period read
    items = read_with(session)
    by_id = {i.id: i for i in items}
    ahead = by_id["bitbucket:woodgrove:portal:pr:30"]
    assert ahead.flags == ["upcoming"] and ahead.start == NOW.isoformat()
    assert ahead.detail == "state: open" and ahead.title == "Add export endpoint PMNV-99"
    assert ahead.link == "https://bitbucket.org/acme/portal/pull-requests/30"
    period = by_id["bitbucket:woodgrove:portal:pr:17"]  # the period item wins: real start, no flag, one item
    assert period.flags == [] and period.start == "2026-12-08T13:00:12.345678+00:00"
    assert [i.id for i in items].count("bitbucket:woodgrove:portal:pr:17") == 1


def test_ahead_queries_use_the_account_id():
    session = FakeSession()
    read_with(session)
    assert session.ahead_queries() == [
        f'state = "OPEN" AND reviewers.account_id = "{ME}"',
        f'state = "OPEN" AND author.account_id = "{ME}"',
    ]
    for _, params in session.calls[-2:]:
        assert params["pagelen"] == bitbucket.PAGE_LENGTH
        assert params["fields"] == "+values.participants"


def test_without_now_nothing_is_read_ahead():
    session = FakeSession(review=[load("pr_review_requested.json")])
    items = bitbucket.read_repo("portal", "acme", "portal", "woodgrove", session, ME, PERIOD)
    assert ahead_rows(items) == {} and session.ahead_queries() == []


@pytest.mark.parametrize("status, reason", [
    (429, "Bitbucket answered HTTP 429"),
    (500, "Bitbucket answered HTTP 500"),
    (403, "Bitbucket rejected the email and token (HTTP 403)"),
])
def test_failed_ahead_listing_keeps_the_period_items(status, reason, capsys):
    session = FakeSession(ahead_status=status, review=[load("pr_review_requested.json")])
    items = read_with(session)
    assert sorted(i.id for i in items) == ["bitbucket:woodgrove:portal:pr:17", "bitbucket:woodgrove:portal:pr:17:approval"]
    err = capsys.readouterr().err
    assert f"WARNING: bitbucket could not read the open pull requests in portal: {reason}" in err


def test_failed_second_ahead_listing_drops_both_ahead_lists(capsys):
    # the review list succeeded, the authored list fails: nothing half-ahead is kept
    class Half(FakeSession):
        def get(self, url, params=None, timeout=None):
            if params and "author.account_id" in params.get("q", ""):
                return FakeResponse({"error": {}}, 500)
            return super().get(url, params, timeout)

    items = read_with(Half(review=[load("pr_review_requested.json")]))
    assert ahead_rows(items) == {}
    assert len(items) == 2
    assert "WARNING: bitbucket could not read the open pull requests in portal" in capsys.readouterr().err


@pytest.mark.parametrize("which", ["review", "authored"])
def test_malformed_ahead_row_keeps_the_period_items(which, capsys):
    bad = {"title": "no id", "state": "OPEN"}
    session = FakeSession(**{which: [load("pr_review_requested.json"), bad]})
    items = read_with(session)  # does not raise
    assert sorted(i.id for i in items) == ["bitbucket:woodgrove:portal:pr:17", "bitbucket:woodgrove:portal:pr:17:approval"]
    assert "WARNING: bitbucket could not read the open pull requests in portal" in capsys.readouterr().err


@pytest.mark.parametrize("which", ["review", "authored"])
@pytest.mark.parametrize("title", [5, ["a", "list"], {"x": 1}])
def test_ahead_row_with_a_title_that_is_not_text_keeps_the_period_items(which, title, capsys):
    session = FakeSession(**{which: [dict(load("pr_review_requested.json"), title=title)]})
    items = read_with(session)  # does not raise
    assert sorted(i.id for i in items) == ["bitbucket:woodgrove:portal:pr:17", "bitbucket:woodgrove:portal:pr:17:approval"]
    assert "WARNING: bitbucket could not read the open pull requests in portal: " in capsys.readouterr().err


def test_participants_in_the_listing_make_no_by_id_request():
    session = FakeSession(review=[load("pr_review_requested.json")])
    read_with(session)
    by_id = [url for url, _ in session.calls if url.endswith("/pullrequests/21")]
    assert by_id == []


def test_failed_by_id_fallback_keeps_the_period_items(capsys):
    whole = load("pr_review_requested.json")
    row = {k: v for k, v in whole.items() if k != "participants"}

    class NoWhole(FakeSession):
        def get(self, url, params=None, timeout=None):
            if url.endswith("/pullrequests/21"):
                self.calls.append((url, params))
                return FakeResponse({"error": {}}, 500)
            return super().get(url, params, timeout)

    items = read_with(NoWhole(review=[row]))
    assert sorted(i.id for i in items) == ["bitbucket:woodgrove:portal:pr:17", "bitbucket:woodgrove:portal:pr:17:approval"]
    err = capsys.readouterr().err
    assert "WARNING: bitbucket could not read the open pull requests in portal: PR #21: Bitbucket answered HTTP 500" in err


def test_a_failed_period_read_still_skips_the_repo():
    with pytest.raises(TargetUnavailable):
        read_with(FakeSession(status=500))


def test_collect_passes_the_run_time_to_the_ahead_read(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "portal", "git@bitbucket.org:acme/portal.git")
    keyring.set_password("work-summary", "bitbucket:acme", "tok")
    session = FakeSession(review=[load("pr_review_requested.json")])
    monkeypatch.setattr(bitbucket, "make_session", lambda email, token: session)
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    ((_, items),) = list(bitbucket.collect_bitbucket({}, "woodgrove", client_cfg([("portal", repo)]), PERIOD, ctx))
    (ahead,) = ahead_rows(items).values()
    assert ahead.id.endswith(":pr:21:review-requested") and ahead.start == NOW.isoformat()
