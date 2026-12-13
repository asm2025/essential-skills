import os
import subprocess
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from gitrepo import ME, commit, git, init
from ws.items import Item
from ws.period import resolve_period
from ws.sources.base import RunContext, SourceUnavailable, TargetUnavailable
from ws.sources.git import collect_git, configured, parse_git_log, read_repo

OTHER = "someone.else@example.com"
TORONTO = ZoneInfo("America/Toronto")
MON_FRI = ["mon", "tue", "wed", "thu", "fri"]
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
PERIOD = resolve_period(
    None, start=date(2026, 12, 7), end=date(2026, 12, 11), tz=TORONTO, work_week=MON_FRI, now=NOW
)


def read(repo, authors=(ME,), name="portal", period=PERIOD):
    return read_repo(name, str(repo), "woodgrove", set(authors), period)


def titles(items):
    return sorted(i.title for i in items)


def test_filters_author_case_insensitive(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "mine", email="Alex.Morgan@Woodgrove.com")
    commit(repo, "theirs", email=OTHER)
    items = read(repo)
    assert titles(items) == ["mine"]
    assert items[0].people == [ME]


def test_item_fields(tmp_path):
    repo = init(tmp_path / "portal")
    full = commit(repo, "Fix PMNV-12 login", when="2026-12-08T10:00:00+00:00", lines=3)
    (item,) = read(repo)
    assert item == Item(
        id=f"git:woodgrove:portal:{full[:12]}", source="git", kind="commit",
        start="2026-12-08T05:00:00-05:00", end=None, title="Fix PMNV-12 login",
        detail="1 files, +3 -0", client="woodgrove", project="portal",
        people=[ME], refs=["PMNV-12"],
    )


def test_all_branches_and_dedupe(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "on main")
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "on side")
    git(repo, "checkout", "-q", "main")
    items = read(repo)
    assert titles(items) == ["on main", "on side"]
    assert len({i.id for i in items}) == 2


def test_no_merges(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "side")
    commit(repo, "side work")
    git(repo, "checkout", "-q", "main")
    commit(repo, "main work")
    env = {
        "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": ME, "GIT_AUTHOR_DATE": "2026-12-09T10:00:00+00:00",
        "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": ME, "GIT_COMMITTER_DATE": "2026-12-09T10:00:00+00:00",
    }
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge side", "side", env=env)
    assert "Merge side" in git(repo, "log", "--pretty=%s")
    assert titles(read(repo)) == ["base", "main work", "side work"]


def test_two_author_emails(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "work address")
    commit(repo, "personal address", email="alex@personal.example")
    commit(repo, "stranger", email=OTHER)
    items = read(repo, authors=(ME, "alex@personal.example"))
    assert titles(items) == ["personal address", "work address"]


def test_refs_from_branch(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "initial")
    git(repo, "checkout", "-q", "-b", "feature/PMNV-33")
    commit(repo, "wip one")
    commit(repo, "wip two")
    items = {i.title: i for i in read(repo)}
    assert items["wip one"].refs == ["PMNV-33"]
    assert items["wip two"].refs == ["PMNV-33"]


def test_refs_from_subject_and_branch_together(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "initial")
    git(repo, "checkout", "-q", "-b", "feature/PMNV-33")
    commit(repo, "PMNV-7 and PMNV-33 done")
    (item,) = [i for i in read(repo) if i.title != "initial"]
    assert item.refs == ["PMNV-7", "PMNV-33"]


def test_author_date_rules(tmp_path):
    repo = init(tmp_path / "portal")
    # Authored in the period, committed (rebased) after its end: kept.
    commit(repo, "authored in", when="2026-12-09T10:00:00+00:00", committed="2026-12-20T10:00:00+00:00")
    # Authored before the period, committed (rebased) inside it: left out.
    commit(repo, "authored before", when="2026-12-01T10:00:00+00:00", committed="2026-12-09T10:00:00+00:00")
    assert titles(read(repo)) == ["authored in"]


def test_period_bounds_use_client_zone(tmp_path):
    repo = init(tmp_path / "portal")
    # 01:30 Cairo (+02:00) on Tuesday 12-08 is 18:30 Monday 12-07 in Toronto: inside the period.
    commit(repo, "late night", when="2026-12-08T01:30:00+02:00")
    # 02:00 Cairo on Monday 12-07 is 19:00 Sunday 12-06 in Toronto: before the period.
    commit(repo, "sunday evening", when="2026-12-07T02:00:00+02:00")
    # 23:00 Toronto on Friday 12-11 is the last hour of the period; Saturday 00:30 is out.
    commit(repo, "friday night", when="2026-12-11T23:00:00-05:00")
    commit(repo, "saturday", when="2026-12-12T00:30:00-05:00")
    items = {i.title: i for i in read(repo)}
    assert sorted(items) == ["friday night", "late night"]
    assert items["late night"].start == "2026-12-07T18:30:00-05:00"


def test_path_with_spaces(tmp_path):
    repo = init(tmp_path / "my repo")
    commit(repo, "spaced")
    assert titles(read(repo)) == ["spaced"]


def test_not_a_repo(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    with pytest.raises(TargetUnavailable) as exc:
        read(folder)
    assert exc.value.reason == "not a git repo"
    assert exc.value.target == "portal"


def test_folder_inside_a_repo_is_not_a_repo(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "root commit")
    sub = repo / "src"
    sub.mkdir()
    with pytest.raises(TargetUnavailable) as exc:
        read(sub)
    assert exc.value.reason == "not a git repo"


def test_missing_path(tmp_path):
    with pytest.raises(TargetUnavailable) as exc:
        read(tmp_path / "nope")
    assert exc.value.reason.startswith("path not found")


def test_empty_repo(tmp_path):
    repo = init(tmp_path / "portal")
    assert read(repo) == []


def test_detached_head(tmp_path):
    repo = init(tmp_path / "portal")
    first = commit(repo, "first")
    git(repo, "checkout", "-q", "--detach", first)
    commit(repo, "detached work")
    assert titles(read(repo)) == ["detached work", "first"]


def test_empty_commit_has_zero_stat(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "base")
    env = {
        "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": ME, "GIT_AUTHOR_DATE": "2026-12-09T10:00:00+00:00",
        "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": ME, "GIT_COMMITTER_DATE": "2026-12-09T10:00:00+00:00",
    }
    git(repo, "commit", "-q", "--allow-empty", "-m", "empty", env=env)
    items = {i.title: i for i in read(repo)}
    assert items["empty"].detail == "0 files, +0 -0"


def test_unicode_subject(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "إصلاح الخطأ - fix résumé")
    assert titles(read(repo)) == ["إصلاح الخطأ - fix résumé"]


def test_parse_git_log_pure():
    text = (
        "\x1e" + "a" * 40 + "\x1f2026-12-08T10:00:00+00:00\x1f" + ME + "\x1fsubject PMNV-1\x1frefs/heads/main"
        + "\n\n 2 files changed, 5 insertions(+), 1 deletion(-)\n"
        + "\x1e" + "a" * 40 + "\x1f2026-12-08T10:00:00+00:00\x1f" + ME + "\x1fduplicate\x1frefs/heads/x"
        + "\n\n 1 file changed, 1 insertion(+)\n"
        + "\x1e" + "b" * 40 + "\x1f2026-12-08T10:00:00+00:00\x1f" + OTHER + "\x1fnot mine\x1frefs/heads/main"
        + "\n"
    )
    items = parse_git_log(text, "portal", "woodgrove", {ME.upper()}, PERIOD)
    assert [i.title for i in items] == ["subject PMNV-1"]
    assert items[0].detail == "2 files, +5 -1"
    assert items[0].id == "git:woodgrove:portal:" + "a" * 12


def test_same_repo_name_in_two_clients_gives_distinct_ids():
    text = (
        "\x1e" + "a" * 40 + "\x1f2026-12-08T10:00:00+00:00\x1f" + ME + "\x1fsubject\x1frefs/heads/main"
        + "\n\n 1 file changed, 1 insertion(+)\n"
    )
    a = parse_git_log(text, "web", "acme", {ME}, PERIOD)
    b = parse_git_log(text, "web", "globex", {ME}, PERIOD)
    assert a and {i.id for i in a}.isdisjoint({i.id for i in b})
    assert a[0].id.startswith("git:acme:web:")


def test_two_config_repos_on_one_folder_are_read_once(tmp_path):
    repo = init(tmp_path / "web")
    commit(repo, "only commit")
    client_cfg = {
        "author_emails": [ME],
        "repos": [{"name": "web", "path": str(repo)}, {"name": "web2", "path": str(repo)}],
    }
    states = []
    items = []
    for target, got in collect_git({}, "woodgrove", client_cfg, PERIOD, ctx(tmp_path)):
        states.append(target)
        items.extend(got)
    assert states == ["web"]
    assert len(items) == 1 and items[0].project == "web"


def collect_all(client, client_cfg, tmp_path):
    states = []
    items = []
    for target, got in collect_git({}, client, client_cfg, PERIOD, ctx(tmp_path)):
        states.append(target)
        items.extend(got)
    return states, items


def test_two_clients_on_one_folder_each_read_it(tmp_path):
    repo = init(tmp_path / "web")
    commit(repo, "only commit")
    results = {}
    for client in ("acme", "globex"):
        cfg = {"author_emails": [ME], "repos": [{"name": "web", "path": str(repo)}]}
        results[client] = collect_all(client, cfg, tmp_path)
    for client, (states, items) in results.items():
        assert states == ["web"] and [i.client for i in items] == [client]
    assert {i.id for i in results["acme"][1]}.isdisjoint({i.id for i in results["globex"][1]})


def test_a_tilde_path_to_an_already_listed_folder_is_skipped(tmp_path, monkeypatch):
    repo = init(tmp_path / "web")
    commit(repo, "only commit")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    cfg = {"author_emails": [ME], "repos": [{"name": "web", "path": str(repo)}, {"name": "home", "path": "~/web"}]}
    states, items = collect_all("acme", cfg, tmp_path)
    assert states == ["web"] and len(items) == 1


@pytest.mark.skipif(os.name != "nt", reason="folder names differ by case only where the file system ignores case")
def test_a_path_differing_only_in_case_is_skipped(tmp_path):
    repo = init(tmp_path / "web")
    commit(repo, "only commit")
    cfg = {"author_emails": [ME], "repos": [{"name": "web", "path": str(repo)},
                                            {"name": "upper", "path": str(repo).upper()}]}
    states, items = collect_all("acme", cfg, tmp_path)
    assert states == ["web"] and len(items) == 1


def test_configured():
    assert configured({"repos": [{"name": "p", "path": "x"}]})
    assert not configured({"repos": []})
    assert not configured({})


def ctx(tmp_path):
    return RunContext(run_dir=tmp_path, deep=False, now=NOW)


def test_collect_git_serves_good_targets_after_a_bad_one(tmp_path):
    good = init(tmp_path / "good")
    commit(good, "ok work")
    client_cfg = {
        "author_emails": [ME],
        "repos": [
            {"name": "plain", "path": str(tmp_path / "missing")},
            {"name": "good", "path": str(good)},
        ],
    }
    iterator = iter(collect_git({}, "woodgrove", client_cfg, PERIOD, ctx(tmp_path)))
    with pytest.raises(TargetUnavailable) as exc:
        next(iterator)
    assert exc.value.target == "plain"
    target, items = next(iterator)
    assert target == "good"
    assert titles(items) == ["ok work"]
    with pytest.raises(StopIteration):
        next(iterator)


def test_collect_git_without_author_emails(tmp_path):
    with pytest.raises(SourceUnavailable) as exc:
        collect_git({}, "woodgrove", {"author_emails": [], "repos": [{"name": "p", "path": "x"}]}, PERIOD, ctx(tmp_path))
    assert "author" in exc.value.reason


def test_git_runs_with_the_c_locale_so_its_messages_can_be_matched(tmp_path, monkeypatch):
    from ws.sources import git as git_source

    repo = init(tmp_path / "portal")
    commit(repo, "one", when="2026-12-08T10:00:00+00:00")
    seen = []
    real = git_source.subprocess.run

    def spy(command, **kwargs):
        seen.append(kwargs["env"])
        return real(command, **kwargs)

    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")
    monkeypatch.setattr(git_source.subprocess, "run", spy)
    git_source.read_repo("portal", str(repo), "woodgrove", {ME}, PERIOD)
    git_source._repo_problem(str(repo))
    assert len(seen) == 2
    assert all(env["LC_ALL"] == "C" and env["LANGUAGE"] == "C" for env in seen)


def test_a_repo_with_no_commits_is_empty_not_an_error(tmp_path):
    from ws.sources import git as git_source

    repo = init(tmp_path / "empty")
    assert git_source.read_repo("empty", str(repo), "woodgrove", {ME}, PERIOD) == []
