import json
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import ws.sources.github as github
from ws.items import Item, item_from_dict
from ws.period import resolve_period
from ws import remotes
from ws.remotes import origin_url, parse_remote
from ws.sources import CONFIGURED, READERS
from ws.sources.base import RunContext, SourceUnavailable, TargetUnavailable
from ws.sources.github import (
    GhError,
    parse_paginated,
    pr_to_item,
    review_comment_to_item,
    review_comments_by,
    review_to_item,
    reviews_by,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "github"
TORONTO = ZoneInfo("America/Toronto")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
PERIOD = resolve_period(
    None, start=date(2026, 12, 7), end=date(2026, 12, 11), tz=TORONTO,
    work_week=["mon", "tue", "wed", "thu", "fri"], now=NOW,
)
LOGIN = "asm2025"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("url, expected", [
    ("git@github.com:o/r.git", ("github.com", "o", "r")),
    ("git@github.com:o/r", ("github.com", "o", "r")),
    ("https://github.com/o/r", ("github.com", "o", "r")),
    ("https://github.com/o/r.git", ("github.com", "o", "r")),
    ("https://github.com/o/r/", ("github.com", "o", "r")),
    ("https://github.com/o/r.git/", ("github.com", "o", "r")),
    ("ssh://git@bitbucket.org/ws/r.git", ("bitbucket.org", "ws", "r")),
    ("ssh://git@bitbucket.org:22/ws/r.git", ("bitbucket.org", "ws", "r")),
    ("https://user@bitbucket.org/ws/r.git", ("bitbucket.org", "ws", "r")),
    ("https://user:secret@Bitbucket.org/ws/r.git", ("bitbucket.org", "ws", "r")),
    ("  https://github.com/o/r  ", ("github.com", "o", "r")),
])
def test_parse_remote_forms(url, expected):
    assert parse_remote(url) == expected


@pytest.mark.parametrize("url", [
    "", "not a url", "C:\\work\\repo", "D:/work/repo", "/srv/git/repo.git",
    "https://github.com/onlyowner", "https://github.com/", "file:///srv/repo",
])
def test_parse_remote_rejects_other_forms(url):
    assert parse_remote(url) is None


def run_git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def make_repo(path, origin=None):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    if origin:
        run_git(path, "remote", "add", "origin", origin)
    return path


def test_origin_url(tmp_path):
    repo = make_repo(tmp_path / "with origin", "git@github.com:acme/portal.git")
    assert origin_url(repo) == "git@github.com:acme/portal.git"
    assert origin_url(make_repo(tmp_path / "no origin")) is None
    assert origin_url(tmp_path / "missing") is None


def test_origin_url_does_not_climb_into_a_parent_repo(tmp_path):
    make_repo(tmp_path / "outer", "git@github.com:acme/outer.git")
    inner = tmp_path / "outer" / "not-a-repo"
    inner.mkdir()
    assert origin_url(inner) is None


def test_pr_to_item():
    item = pr_to_item(load("pr.json"), "portal", "woodgrove")
    assert item.kind == "pull_request"
    assert item.source == "github"
    assert item.id == "github:woodgrove:portal:pr:42"
    assert item.link == "https://github.com/acme/portal/pull/42"
    assert item.refs == ["PMNV-77"]
    assert item.project == "portal"
    assert item.client == "woodgrove"
    assert item.title == "Add export for PMNV-77"
    assert item.start == "2026-12-08T14:30:00+00:00"
    assert item.end is None
    assert item.detail == "state: closed"
    item_from_dict(json.loads(json.dumps(item.__dict__)))  # matches the schema


def test_pr_to_item_accepts_odd_time_shapes():
    pr = dict(load("pr.json"), createdAt="2026-12-08T14:30:00.1234567Z")
    assert pr_to_item(pr, "portal", "woodgrove").start == "2026-12-08T14:30:00.123456+00:00"


def test_review_to_item_in_period_only():
    pr = load("pr_review.json")
    items = reviews_by(load("reviews.json"), pr, LOGIN, "portal", "woodgrove", PERIOD)
    assert [i.id for i in items] == ["github:woodgrove:portal:review:9001"]
    (item,) = items
    assert item.kind == "review"
    assert item.title == "Reviewed PR #51: Fix PMNV-80 timeout"
    assert item.detail == "approved: Looks good, PMNV-80 verified"
    assert item.refs == ["PMNV-80"]
    assert item.link == "https://github.com/acme/portal/pull/51#pullrequestreview-9001"
    assert item.start == "2026-12-09T15:00:00+00:00"


def test_review_to_item_without_body():
    review = dict(load("reviews.json")[0], body="", state="CHANGES_REQUESTED")
    item = review_to_item(review, load("pr_review.json"), "portal", "woodgrove")
    assert item.detail == "changes requested"


def test_review_comments_mine_only():
    items = review_comments_by(load("review_comments.json"), LOGIN, "portal", "woodgrove", PERIOD)
    assert [i.id for i in items] == ["github:woodgrove:portal:review-comment:7001"]
    (item,) = items
    assert item.kind == "review"
    assert item.detail.startswith("comment:")
    assert "src/export.py" in item.detail
    assert item.title == "Review comment on PR #51"
    assert item.refs == ["PMNV-80"]
    assert item.link.endswith("#discussion_r7001")


def test_review_comment_to_item_direct():
    item = review_comment_to_item(load("review_comments.json")[0], "portal", "woodgrove")
    assert isinstance(item, Item)
    assert item.start == "2026-12-10T09:00:00+00:00"


def test_parse_paginated_joins_arrays():
    assert parse_paginated('[{"a": 1}]\n[{"a": 2},{"a": 3}]') == [{"a": 1}, {"a": 2}, {"a": 3}]
    assert parse_paginated("") == []
    assert parse_paginated("[]\n[]") == []
    with pytest.raises(GhError):
        parse_paginated("not json")


class FakeGh:
    """Answers the gh calls the reader makes with fixture JSON, and records them."""

    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def __call__(self, args):
        self.calls.append(list(args))
        if self.fail_on and self.fail_on in " ".join(args):
            raise GhError("HTTP 404: Not Found")
        if args == ["auth", "status", "--hostname", "github.com"]:
            return ""
        if args == ["api", "user", "--jq", ".login"]:
            return LOGIN + "\n"
        if args[:2] == ["search", "prs"]:
            if "--state" in args:  # the searches for the open pull requests ahead
                if "--review-requested" in args:
                    return json.dumps([load("pr_open_review.json")])
                return json.dumps([load("pr_open_authored.json")])
            if "--author" in args:
                return json.dumps([load("pr.json")])
            return json.dumps([load("pr_review.json")])
        if args[0] == "api" and "pulls/51/reviews" in args[-1]:
            return json.dumps(load("reviews.json"))
        if args[0] == "api" and "pulls/comments" in args[-1]:
            return json.dumps(load("review_comments.json"))
        raise AssertionError(f"unexpected gh call {args}")


def test_read_repo_with_fake_gh():
    gh = FakeGh()
    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, gh)
    assert sorted(i.id for i in items) == [
        "github:woodgrove:portal:pr:42",
        "github:woodgrove:portal:review-comment:7001",
        "github:woodgrove:portal:review:9001",
    ]
    searches = [c for c in gh.calls if c[:2] == ["search", "prs"]]
    assert len(searches) == 2
    for call in searches:
        assert call[call.index("--repo") + 1] == "acme/portal"
        assert call[call.index("--updated") + 1] == ">=2026-12-07T05:00:00Z"
        assert call[call.index("--json") + 1] == "number,title,url,createdAt,closedAt,state"
    assert any("--author" in c and c[c.index("--author") + 1] == "@me" for c in searches)
    assert any("--reviewed-by" in c and c[c.index("--reviewed-by") + 1] == "@me" for c in searches)
    comments_call = next(c for c in gh.calls if "pulls/comments" in c[-1])
    assert "--paginate" in comments_call
    assert "since=2026-12-07T05:00:00Z" in comments_call[-1]


def test_search_has_no_upper_bound_on_updated():
    gh = FakeGh()
    github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, gh)
    searches = [c for c in gh.calls if c[:2] == ["search", "prs"]]
    assert searches
    for call in searches:
        assert call[call.index("--updated") + 1] == ">=2026-12-07T05:00:00Z"


def test_search_limit_warning_says_to_start_later(capsys, monkeypatch):
    class Full(FakeGh):
        def __call__(self, args):
            if args[:2] == ["search", "prs"]:
                self.calls.append(list(args))
                return json.dumps([load("pr_review.json")])
            return super().__call__(args)

    monkeypatch.setattr(github, "SEARCH_LIMIT", "1")
    github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, Full())
    err = capsys.readouterr().err
    assert "pull requests of this period may be missing (read a period that starts later)" in err
    assert "shorter period" not in err


def open_searches(gh):
    return [c for c in gh.calls if c[:2] == ["search", "prs"] and "--state" in c]


def test_review_requested_pr_is_an_upcoming_item():
    gh = FakeGh()
    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, gh, now=NOW)
    item = next(i for i in items if i.id == "github:woodgrove:portal:pr:60:review-requested")
    assert item.kind == "pull_request"
    assert item.source == "github"
    assert item.title == "Review requested: PR #60: Rework PMNV-91 retry policy"
    assert item.detail == "state: open; review requested"
    assert item.link == "https://github.com/acme/portal/pull/60"
    assert item.refs == ["PMNV-91"]
    assert item.flags == ["upcoming"]
    assert item.start == NOW.isoformat()
    assert item.end is None
    assert (item.client, item.project) == ("woodgrove", "portal")
    item_from_dict(json.loads(json.dumps(item.__dict__)))  # matches the schema
    search = next(c for c in open_searches(gh) if "--review-requested" in c)
    assert search[search.index("--review-requested") + 1] == "@me"
    assert search[search.index("--repo") + 1] == "acme/portal"
    assert search[search.index("--state") + 1] == "open"
    assert "--updated" not in search
    assert search[search.index("--limit") + 1] == github.SEARCH_LIMIT
    assert search[search.index("--json") + 1] == github.SEARCH_FIELDS


def test_open_authored_pr_outside_the_period_is_upcoming():
    gh = FakeGh()
    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, gh, now=NOW)
    item = next(i for i in items if i.id == "github:woodgrove:portal:pr:61")
    assert item.detail == "state: open"
    assert item.title == "Draft PMNV-92 audit log"
    assert item.flags == ["upcoming"]
    assert item.start == NOW.isoformat()
    search = next(c for c in open_searches(gh) if "--author" in c)
    assert search[search.index("--author") + 1] == "@me"
    assert search[search.index("--state") + 1] == "open"
    assert "--updated" not in search


def test_open_authored_pr_read_for_the_period_keeps_its_period_item():
    class Open(FakeGh):
        def __call__(self, args):
            if args[:2] == ["search", "prs"] and "--state" in args and "--author" in args:
                self.calls.append(list(args))
                return json.dumps([dict(load("pr.json"), state="open")])
            return super().__call__(args)

    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, Open(), now=NOW)
    same = [i for i in items if i.id == "github:woodgrove:portal:pr:42"]
    assert len(same) == 1
    assert same[0].flags == []
    assert same[0].start == "2026-12-08T14:30:00+00:00"
    assert same[0].detail == "state: closed"


def test_no_ahead_searches_without_now():
    gh = FakeGh()
    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, gh)
    assert open_searches(gh) == []
    assert not any("upcoming" in i.flags for i in items)


def test_failed_ahead_search_keeps_the_period_items(capsys):
    gh = FakeGh(fail_on="--review-requested")
    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, gh, now=NOW)
    assert sorted(i.id for i in items) == [
        "github:woodgrove:portal:pr:42",
        "github:woodgrove:portal:review-comment:7001",
        "github:woodgrove:portal:review:9001",
    ]
    err = capsys.readouterr().err
    assert "WARNING: github could not read the open pull requests in portal: HTTP 404: Not Found" in err


@pytest.mark.parametrize("row", [
    "not a dict",
    {"title": "no number", "url": "https://github.com/acme/portal/pull/70"},
    {"number": "70", "title": "number is a string"},
    {"number": True, "title": "number is a bool"},
    {"number": 70, "title": 5},
    {"number": 70, "title": ["a", "list"]},
])
@pytest.mark.parametrize("search", ["--review-requested", "--author"])
def test_malformed_ahead_row_keeps_the_period_items(capsys, search, row):
    class Bad(FakeGh):
        def __call__(self, args):
            if args[:2] == ["search", "prs"] and "--state" in args and search in args:
                self.calls.append(list(args))
                return json.dumps([row])
            return super().__call__(args)

    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, Bad(), now=NOW)
    assert sorted(i.id for i in items) == [
        "github:woodgrove:portal:pr:42",
        "github:woodgrove:portal:review-comment:7001",
        "github:woodgrove:portal:review:9001",
    ]
    assert "WARNING: github could not read the open pull requests in portal: " in capsys.readouterr().err


def test_ahead_row_with_a_null_title_is_kept():
    class Null(FakeGh):
        def __call__(self, args):
            if args[:2] == ["search", "prs"] and "--state" in args and "--author" in args:
                self.calls.append(list(args))
                return json.dumps([{"number": 71, "title": None, "url": "https://github.com/acme/portal/pull/71"}])
            return super().__call__(args)

    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, Null(), now=NOW)
    assert next(i for i in items if i.id == "github:woodgrove:portal:pr:71").title == ""


def test_failed_authored_ahead_search_drops_both_ahead_lists(capsys):
    gh = FakeGh()
    real = gh.__call__

    def fail_authored(args):
        if args[:2] == ["search", "prs"] and "--state" in args and "--author" in args:
            raise GhError("rate limited")
        return real(args)

    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, fail_authored, now=NOW)
    assert not any("upcoming" in i.flags for i in items)
    assert sorted(i.id for i in items) == [
        "github:woodgrove:portal:pr:42",
        "github:woodgrove:portal:review-comment:7001",
        "github:woodgrove:portal:review:9001",
    ]
    assert "could not read the open pull requests in portal: rate limited" in capsys.readouterr().err


def test_ahead_search_limit_warning_names_open_pull_requests(capsys, monkeypatch):
    class Full(FakeGh):
        def __call__(self, args):
            if args[:2] == ["search", "prs"] and "--review-requested" in args:
                self.calls.append(list(args))
                row = load("pr_open_review.json")
                return json.dumps([row, dict(row, number=row["number"] + 1)])  # two rows: the limit is 2
            return super().__call__(args)

    monkeypatch.setattr(github, "SEARCH_LIMIT", "2")  # every other search returns one row
    github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, Full(), now=NOW)
    err = capsys.readouterr().err
    assert err.splitlines() == [
        "WARNING: github search for open pull requests in acme/portal hit the 2 result limit; "
        "some open pull requests may be missing"
    ]


def test_collect_github_passes_the_run_time_to_the_reader(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "gh", "https://github.com/acme/portal.git")
    gh = FakeGh()
    monkeypatch.setattr(github.shutil, "which", lambda name: "gh")
    monkeypatch.setattr(github, "run_gh", gh)
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    ((_, items),) = list(github.collect_github({}, "woodgrove", client_cfg(("portal", repo)), PERIOD, ctx))
    ahead = [i for i in items if "upcoming" in i.flags]
    assert sorted(i.id for i in ahead) == [
        "github:woodgrove:portal:pr:60:review-requested",
        "github:woodgrove:portal:pr:61",
    ]
    assert {i.start for i in ahead} == {NOW.isoformat()}


def test_ssh_alias_resolves_to_github(monkeypatch):
    def fake_run(cmd, **kw):
        assert cmd[:2] == ["ssh", "-G"] and cmd[-1] == "github-work" and cmd[-2] == "--"
        assert kw["stdin"] == subprocess.DEVNULL and kw["timeout"] == 5
        return subprocess.CompletedProcess(cmd, 0, stdout="user git\nhostname github.com\nport 22\n", stderr="")

    monkeypatch.setattr(remotes.subprocess, "run", fake_run)
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("git@github-work:acme/web.git") == ("github.com", "acme", "web")


def test_ssh_github_com_on_443_is_github_without_running_ssh(monkeypatch):
    monkeypatch.setattr(remotes.subprocess, "run", lambda *a, **k: pytest.fail("ssh must not run for a known host"))
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("ssh://git@ssh.github.com:443/acme/web.git") == ("github.com", "acme", "web")


def test_known_hosts_and_https_never_start_ssh(monkeypatch):
    monkeypatch.setattr(remotes.subprocess, "run", lambda *a, **k: pytest.fail("ssh must not run"))
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("git@github.com:acme/web.git") == ("github.com", "acme", "web")
    assert remotes.resolve_remote("git@altssh.bitbucket.org:team/repo.git") == ("bitbucket.org", "team", "repo")
    assert remotes.resolve_remote("https://git.example.com/acme/web.git") == ("git.example.com", "acme", "web")


def test_ssh_answer_on_ssh_github_com_maps_to_github(monkeypatch):
    out = subprocess.CompletedProcess([], 0, stdout="hostname ssh.github.com\n", stderr="")
    monkeypatch.setattr(remotes.subprocess, "run", lambda *a, **k: out)
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("git@gh-443:acme/web.git") == ("github.com", "acme", "web")


def test_ssh_alias_is_asked_once_per_host(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="hostname github.com\n", stderr="")

    monkeypatch.setattr(remotes.subprocess, "run", fake_run)
    remotes.clear_origin_cache()
    remotes.resolve_remote("git@github-work:acme/web.git")
    remotes.resolve_remote("git@github-work:acme/api.git")
    assert len(calls) == 1
    remotes.clear_origin_cache()
    remotes.resolve_remote("git@github-work:acme/web.git")
    assert len(calls) == 2


@pytest.mark.parametrize("failure", [OSError("no ssh"), subprocess.TimeoutExpired("ssh", 5)])
def test_ssh_failure_keeps_the_alias(monkeypatch, failure):
    def fail(*a, **k):
        raise failure

    monkeypatch.setattr(remotes.subprocess, "run", fail)
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("git@github-work:acme/web.git")[0] == "github-work"


def test_ssh_nonzero_exit_keeps_the_alias(monkeypatch):
    out = subprocess.CompletedProcess([], 255, stdout="", stderr="bad")
    monkeypatch.setattr(remotes.subprocess, "run", lambda *a, **k: out)
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("git@github-work:acme/web.git")[0] == "github-work"


def test_ssh_host_starting_with_a_dash_never_runs_ssh(monkeypatch):
    monkeypatch.setattr(remotes.subprocess, "run", lambda *a, **k: pytest.fail("ssh must not run for a '-' host"))
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("ssh://-oProxyCommand=evil/acme/web.git")[0] == "-oproxycommand=evil"


def test_ssh_alias_in_an_ssh_url_resolves(monkeypatch):
    def fake_run(cmd, **kw):
        assert cmd[-1] == "gh-alias"
        return subprocess.CompletedProcess(cmd, 0, stdout="hostname github.com\n", stderr="")

    monkeypatch.setattr(remotes.subprocess, "run", fake_run)
    remotes.clear_origin_cache()
    assert remotes.resolve_remote("ssh://gh-alias/acme/web.git") == ("github.com", "acme", "web")


def test_ssh_url_with_an_unknown_host_keeps_it_when_ssh_fails():
    remotes.clear_origin_cache()  # the autouse fake makes `ssh -G` fail
    assert remotes.resolve_remote("ssh://git.example.com/acme/web.git") == ("git.example.com", "acme", "web")


def test_github_repos_reads_an_ssh_alias_origin_as_github(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "portal", "git@gh-work:acme/portal.git")

    real_run = subprocess.run

    def fake_run(cmd, **kw):
        if cmd[:2] == ["ssh", "-G"]:
            assert cmd[-1] == "gh-work"
            return subprocess.CompletedProcess(cmd, 0, stdout="user git\nhostname github.com\n", stderr="")
        return real_run(cmd, **kw)

    monkeypatch.setattr(remotes.subprocess, "run", fake_run)
    remotes.clear_origin_cache()
    cfg = client_cfg(("portal", repo))
    assert github.github_repos(cfg) == [("portal", "acme/portal")]
    assert github.configured(cfg) is True


def test_resolve_remote_of_a_local_path_is_none():
    assert remotes.resolve_remote("/srv/git/web.git") is None


def test_read_repo_skips_a_pr_opened_before_the_period():
    class OldPr(FakeGh):
        def __call__(self, args):
            if args[:2] == ["search", "prs"] and "--author" in args:
                self.calls.append(list(args))
                return json.dumps([dict(load("pr.json"), createdAt="2026-11-02T10:00:00Z")])
            return super().__call__(args)

    items = github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, OldPr())
    assert "github:woodgrove:portal:pr:42" not in [i.id for i in items]


def test_read_repo_gh_failure_is_a_target_problem():
    with pytest.raises(TargetUnavailable) as err:
        github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, FakeGh(fail_on="search prs"))
    assert err.value.target == "portal"
    assert "404" in err.value.reason


def client_cfg(*repos):
    return {"repos": [{"name": n, "path": str(p)} for n, p in repos], "author_emails": []}


def test_registered_in_order():
    assert "github" in READERS and "github" in CONFIGURED
    names = list(READERS)
    assert names.index("git") < names.index("github")


def test_configured_follows_the_origin_host(tmp_path):
    gh_repo = make_repo(tmp_path / "gh", "git@github.com:acme/portal.git")
    bb_repo = make_repo(tmp_path / "bb", "git@bitbucket.org:acme/portal.git")
    bare = make_repo(tmp_path / "bare")
    assert github.configured(client_cfg(("a", gh_repo))) is True
    assert github.configured(client_cfg(("b", bb_repo), ("c", bare), ("d", tmp_path / "gone"))) is False
    assert github.configured(client_cfg()) is False
    assert CONFIGURED["github"](client_cfg(("a", gh_repo))) is True


def test_gh_missing_skips(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "gh", "git@github.com:acme/portal.git")
    cfg = client_cfg(("portal", repo))
    assert github.configured(cfg)
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    with pytest.raises(SourceUnavailable) as err:
        github.collect_github({}, "woodgrove", cfg, PERIOD, ctx)
    assert err.value.reason == "gh not installed"


def test_gh_not_signed_in_skips(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "gh", "git@github.com:acme/portal.git")
    monkeypatch.setattr(github.shutil, "which", lambda name: "gh")
    monkeypatch.setattr(github, "run_gh", lambda args: (_ for _ in ()).throw(GhError("not logged in")))
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    with pytest.raises(SourceUnavailable) as err:
        github.collect_github({}, "woodgrove", client_cfg(("portal", repo)), PERIOD, ctx)
    assert err.value.reason == "gh not signed in"


def test_collect_github_targets(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "gh", "https://github.com/acme/portal.git")
    twin = make_repo(tmp_path / "twin", "git@github.com:acme/portal.git")
    other = make_repo(tmp_path / "bb", "git@bitbucket.org:acme/other.git")
    gh = FakeGh()
    monkeypatch.setattr(github.shutil, "which", lambda name: "gh")
    monkeypatch.setattr(github, "run_gh", gh)
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    cfg = client_cfg(("portal", repo), ("portal-twin", twin), ("other", other))
    results = list(github.collect_github({}, "woodgrove", cfg, PERIOD, ctx))
    assert [target for target, _ in results] == ["portal"]  # one GitHub repo, read once
    assert len(results[0][1]) == 5  # three from the period, two open pull requests ahead
    assert gh.calls[0] == ["auth", "status", "--hostname", "github.com"]  # not whatever host gh lists first
    assert gh.calls[1] == ["api", "user", "--jq", ".login"]


def test_no_github_origin_not_configured(tmp_path, monkeypatch, run_script):
    calls = []
    real_run = subprocess.run

    def recording_run(command, *args, **kwargs):
        calls.append(command[0])
        return real_run(command, *args, **kwargs)

    bb_repo = make_repo(tmp_path / "bb", "git@bitbucket.org:acme/portal.git")
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", recording_run)
        assert github.configured(client_cfg(("bb", bb_repo))) is False
    assert "git" in calls  # the origin was looked up ...
    assert "gh" not in calls  # ... and gh was never run

    home = Path(__import__("os").environ["WORK_SUMMARY_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "version": 1, "me": {"name": "Alex"}, "settings": {}, "audiences": {}, "targets": {}, "rules": [],
        "clients": {"woodgrove": {
            "domains": [], "timezone": "America/Toronto", "work_week": ["mon", "tue", "wed", "thu", "fri"],
            "author_emails": [], "repos": [{"name": "bb", "path": str(bb_repo)}],
        }},
    }
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    result = run_script("collect.py", "run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "github")
    assert result.returncode == 0, result.stderr
    assert "skipped github woodgrove - not configured" in result.stdout.splitlines()


@pytest.mark.parametrize("text, expected", [
    ("2026-12-08T14:30:00Z", "2026-12-08T14:30:00+00:00"),
    ("2026-12-08T14:30:00.1234567Z", "2026-12-08T14:30:00.123456+00:00"),
    ("2026-12-08T14:30:00.5+0100", "2026-12-08T14:30:00.500000+01:00"),
    ("2026-12-08T14:30:00-05", "2026-12-08T14:30:00-05:00"),
    ("2026-12-08T14:30:00", "2026-12-08T14:30:00+00:00"),
    ("2026-12-08 14:30", "2026-12-08T14:30:00+00:00"),
    ("garbage", None), ("", None), (None, None), ("2026-13-40T00:00:00Z", None),
])
def test_parse_source_time(text, expected):
    from ws.times import parse_source_time

    parsed = parse_source_time(text)
    assert (parsed.isoformat() if parsed else None) == expected


def test_the_probe_checks_the_sign_in_on_github_com_only(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "gh", "git@github.com:acme/portal.git")
    gh = FakeGh()
    monkeypatch.setattr(github.shutil, "which", lambda name: "gh")
    monkeypatch.setattr(github, "run_gh", gh)
    (state,) = github.probe({}, "woodgrove", client_cfg(("portal", repo)))
    assert state.status == "ok" and gh.calls == [["auth", "status", "--hostname", "github.com"]]


def test_a_full_search_page_is_warned_about(capsys):
    class Full(FakeGh):
        def __call__(self, args):
            if args[:2] == ["search", "prs"] and "--author" in args:
                self.calls.append(list(args))
                return json.dumps([dict(load("pr.json"), number=n) for n in range(200)])
            return super().__call__(args)

    github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, Full())
    err = capsys.readouterr().err
    assert err.startswith("WARNING:") and "acme/portal" in err and "200" in err and "--author" not in err
    github.read_repo("portal", "acme/portal", "woodgrove", LOGIN, PERIOD, FakeGh())
    assert capsys.readouterr().err == ""  # a short page is silent


def test_the_origin_is_read_once_per_repo_across_configured_and_the_reader(tmp_path, monkeypatch):
    from ws import remotes

    repo = make_repo(tmp_path / "gh", "git@github.com:acme/portal.git")
    reads = []
    real = remotes.subprocess.run

    def spy(command, *args, **kwargs):
        reads.append(command)
        return real(command, *args, **kwargs)

    monkeypatch.setattr(remotes.subprocess, "run", spy)
    monkeypatch.setattr(github.shutil, "which", lambda name: "gh")
    monkeypatch.setattr(github, "run_gh", FakeGh())
    cfg = client_cfg(("portal", repo))
    assert github.configured(cfg)
    ctx = RunContext(run_dir=tmp_path, deep=False, now=NOW)
    list(github.collect_github({}, "woodgrove", cfg, PERIOD, ctx))
    assert len(reads) == 1
