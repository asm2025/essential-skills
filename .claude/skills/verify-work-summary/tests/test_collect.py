import itertools
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from gitrepo import ME, commit, init


def write_config(clients):
    home = Path(os.environ["WORK_SUMMARY_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "version": 1, "me": {"name": "Alex"}, "settings": {}, "audiences": {}, "targets": {},
        "rules": [], "clients": clients,
    }
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")


_clients_made = itertools.count(1)


def client(repos=(), timezone="America/Toronto"):
    """A client; its domain is unique (a domain belongs to one client) and only a client with repos is the author."""
    return {
        "domains": [f"client{next(_clients_made)}.example"], "timezone": timezone,
        "work_week": ["mon", "tue", "wed", "thu", "fri"],
        "author_emails": [ME] if repos else [], "repos": [{"name": n, "path": str(p)} for n, p in repos],
    }


@pytest.fixture
def portal(tmp_path):
    repo = init(tmp_path / "portal")
    commit(repo, "first PMNV-1", when="2026-12-08T10:00:00+00:00")
    commit(repo, "second", when="2026-12-09T10:00:00+00:00")
    commit(repo, "outside the period", when="2026-12-20T10:00:00+00:00")
    return repo


def run_dir_of(stdout):
    first = stdout.splitlines()[0]
    assert first.startswith("RUN=")
    return Path(first[4:])


def collect(run_script, *args):
    return run_script("collect.py", "run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "git", *args)


def test_run_collects_git(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)]), "fabrikam": client()})
    run = tmp_path / "run"
    r = collect(run_script, "--run", run)
    assert r.returncode == 0, r.stderr
    assert run_dir_of(r.stdout) == run.resolve()
    lines = r.stdout.splitlines()
    assert "ok git woodgrove portal 2 items" in lines
    assert "skipped git fabrikam - not configured" in lines
    states = json.loads((run / "sources.json").read_text(encoding="utf-8"))
    assert {"source": "git", "client": "woodgrove", "target": "portal", "status": "ok", "count": 2, "reason": None} in states
    assert {"source": "git", "client": "fabrikam", "target": "", "status": "skipped", "count": 0, "reason": "not configured"} in states
    items = [json.loads(x) for x in (run / "items-git.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sorted(i["title"] for i in items) == ["first PMNV-1", "second"]
    assert all(i["client"] == "woodgrove" and i["project"] == "portal" for i in items)


def test_run_json(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run, "--upcoming-days", "5").returncode == 0
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    assert set(meta) == {"created", "args", "clients"}
    c = meta["clients"]["woodgrove"]
    assert c["start"] == "2026-12-07T00:00:00-05:00"
    assert c["end"] == "2026-12-12T00:00:00-05:00"
    assert c["tz"] == "America/Toronto"
    assert c["workdays"] == ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
    assert c["upcoming_end"] is not None
    assert meta["args"]["upcoming_days"] == 5


def test_run_records_the_ahead_window_without_a_flag(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    r = run_script("collect.py", "run", "--period", "last-month", "--sources", "git", "--run", run)
    assert r.returncode == 0, r.stderr
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    c = meta["clients"]["woodgrove"]
    assert c["upcoming_end"] is not None
    assert re.match(r"^[A-Z][a-z]+ \d{4}$", c["ahead_label"])
    assert meta["args"]["upcoming_days"] is None


def test_run_upcoming_days_overrides_the_label(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    r = collect(run_script, "--run", run, "--upcoming-days", "2")
    assert r.returncode == 0, r.stderr
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    assert meta["clients"]["woodgrove"]["ahead_label"].startswith("the workdays through ")
    assert meta["args"]["upcoming_days"] == 2


def test_default_run_folder_and_clients(run_script, portal):
    write_config({"woodgrove": client([("portal", portal)])})
    r = collect(run_script)
    assert r.returncode == 0, r.stderr
    run = run_dir_of(r.stdout)
    try:
        assert (run / "run.json").exists()
        assert run.name.startswith("work-summary-")
    finally:
        shutil.rmtree(run, ignore_errors=True)


def test_clients_filter(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)]), "fabrikam": client()})
    r = collect(run_script, "--run", tmp_path / "run", "--clients", "woodgrove")
    assert r.returncode == 0, r.stderr
    assert "fabrikam" not in r.stdout


def test_period_word(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    r = run_script("collect.py", "run", "--period", "last-week", "--sources", "git", "--run", tmp_path / "run")
    assert r.returncode == 0, r.stderr
    assert "ok git woodgrove portal" in r.stdout


def test_missing_repo_path_is_skipped(run_script, tmp_path):
    write_config({"woodgrove": client([("gone", tmp_path / "gone")])})
    r = collect(run_script, "--run", tmp_path / "run")
    assert r.returncode == 0, r.stderr
    assert "skipped git woodgrove gone - path not found" in r.stdout
    assert "Traceback" not in r.stderr


def test_odd_repos_never_traceback(run_script, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    empty = init(tmp_path / "empty")
    spaced = init(tmp_path / "my repo")
    commit(spaced, "spaced", when="2026-12-08T10:00:00+00:00")
    write_config({"woodgrove": client([("plain", plain), ("empty", empty), ("spaced", spaced)])})
    r = collect(run_script, "--run", tmp_path / "run")
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert "skipped git woodgrove plain - not a git repo" in lines
    assert "ok git woodgrove empty 0 items" in lines
    assert "ok git woodgrove spaced 1 items" in lines
    assert "Traceback" not in r.stderr


def test_usage_errors(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    assert run_script("collect.py", "run", "--from", "2026-12-07", "--run", tmp_path / "a").returncode == 2
    assert run_script("collect.py", "run", "--period", "today", "--from", "2026-12-07", "--to", "2026-12-08").returncode == 2
    assert run_script("collect.py", "run", "--period", "someday").returncode == 2
    assert run_script("collect.py", "run", "--sources", "nope").returncode == 2
    assert run_script("collect.py", "run", "--clients", "nope").returncode == 2
    assert run_script("collect.py", "run", "--from", "12/07/2026", "--to", "2026-12-08").returncode == 2
    assert run_script("collect.py", "run", "--upcoming-days", "-1").returncode == 2
    assert not (tmp_path / "a").exists()


def test_no_config_is_a_runtime_error(run_script):
    r = collect(run_script)
    assert r.returncode == 1
    assert r.stderr.startswith("ERROR:")


def test_run_refuses_a_config_with_a_next_steps_target(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    home = Path(os.environ["WORK_SUMMARY_HOME"])
    cfg = json.loads((home / "config.json").read_text(encoding="utf-8"))
    cfg["targets"]["old"] = {"sheet": None, "header_row": 1, "row_per": "item", "section": "next_steps",
                             "columns": {"T": "{text}"}}
    (home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    run = tmp_path / "run"
    r = collect(run_script, "--run", run)
    assert r.returncode == 1
    assert "next_steps was replaced by action_items and focus" in r.stderr and "target 'old'" in r.stderr
    assert not run.exists()


def test_note_adds_a_state(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    r = run_script("collect.py", "note", "--run", run, "--source", "teams", "--client", "woodgrove",
                   "--status", "ok", "--count", "4")
    assert r.returncode == 0, r.stderr
    r = run_script("collect.py", "note", "--run", run, "--source", "jira", "--client", "woodgrove",
                   "--status", "skipped", "--reason", "not connected")
    assert r.returncode == 0, r.stderr
    states = json.loads((run / "sources.json").read_text(encoding="utf-8"))
    assert {"source": "teams", "client": "woodgrove", "target": "", "status": "ok", "count": 4, "reason": None} in states
    assert {"source": "jira", "client": "woodgrove", "target": "", "status": "skipped", "count": 0, "reason": "not connected"} in states
    assert len(states) == 3


def test_note_requires_a_run_folder(run_script, tmp_path):
    r = run_script("collect.py", "note", "--run", tmp_path, "--source", "jira", "--client", "c", "--status", "ok")
    assert r.returncode == 1
    assert r.stderr.startswith("ERROR:")
    assert run_script("collect.py", "note", "--run", tmp_path, "--source", "jira", "--client", "c", "--status", "bad").returncode == 2


def test_cleanup_deletes_a_run_folder(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    r = run_script("collect.py", "cleanup", "--run", run)
    assert r.returncode == 0, r.stderr
    assert not run.exists()


def test_run_refuses_a_folder_that_is_not_empty(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    out = tmp_path / "out"
    out.mkdir()
    (out / "report.xlsx").write_text("precious", encoding="utf-8")
    r = collect(run_script, "--run", out)
    assert r.returncode == 1
    assert r.stderr.startswith("ERROR:") and "not empty" in r.stderr
    assert sorted(p.name for p in out.iterdir()) == ["report.xlsx"]  # nothing written into it
    assert collect(run_script, "--run", out / "report.xlsx").returncode == 1  # a file is no run folder


def test_run_never_reuses_a_run_folder(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    stale = (run / "items-git.jsonl").read_text(encoding="utf-8")
    (run / "items-connector-m365.jsonl").write_text("{}\n", encoding="utf-8")
    r = collect(run_script, "--run", run)
    assert r.returncode == 1 and "not empty" in r.stderr
    assert (run / "items-git.jsonl").read_text(encoding="utf-8") == stale  # the earlier run is untouched
    assert (run / "items-connector-m365.jsonl").exists()


def test_run_fills_an_existing_empty_folder(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    run.mkdir()
    r = collect(run_script, "--run", run)
    assert r.returncode == 0, r.stderr
    assert (run / "run.json").exists()


def test_cleanup_deletes_every_file_a_run_makes(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    for name in ("items-connector-m365.jsonl", "report-items.jsonl", "hours-items.jsonl", "unassigned.jsonl",
                 "selection.json", "timesheet-proposed.json", "timesheet.json", "report.json",
                 "selection.json.ab12.tmp", "items-git.jsonl.x.tmp"):
        (run / name).write_text("{}", encoding="utf-8")
    r = run_script("collect.py", "cleanup", "--run", run)
    assert r.returncode == 0, r.stderr
    assert not run.exists()


def test_cleanup_refuses_a_folder_with_a_foreign_file(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    (run / "notes.txt").write_text("mine", encoding="utf-8")
    (run / "sub").mkdir()
    r = run_script("collect.py", "cleanup", "--run", run)
    assert r.returncode == 1
    assert "notes.txt" in r.stderr and "sub" in r.stderr and r.stderr.startswith("ERROR:")
    assert (run / "notes.txt").exists() and (run / "run.json").exists()  # nothing was deleted


def test_cleanup_refuses_other_folders(run_script, tmp_path):
    other = tmp_path / "precious"
    other.mkdir()
    (other / "keep.txt").write_text("keep", encoding="utf-8")
    r = run_script("collect.py", "cleanup", "--run", other)
    assert r.returncode == 1
    assert r.stderr.startswith("ERROR:")
    assert (other / "keep.txt").exists()
    assert run_script("collect.py", "cleanup", "--run", tmp_path / "missing").returncode == 1


def test_upcoming_end_reaches_the_readers_as_datetimes(monkeypatch, tmp_path):
    import collect as collect_module
    from datetime import datetime

    seen = []

    def fake_reader(cfg, name, client_cfg, period, ctx):
        seen.append(ctx)
        return []

    write_config({"woodgrove": client(timezone="America/Toronto"), "fabrikam": client(timezone="Africa/Cairo")})
    monkeypatch.setitem(collect_module.READERS, "git", fake_reader)
    monkeypatch.setitem(collect_module.CONFIGURED, "git", lambda client_cfg: True)
    argv = ["run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "git"]

    assert collect_module.main(argv + ["--run", str(tmp_path / "with"), "--upcoming-days", "2"]) == 0
    ends = seen[0].upcoming_end
    assert set(ends) == {"woodgrove", "fabrikam"}
    assert all(isinstance(v, datetime) and v.tzinfo is not None and v > seen[0].now for v in ends.values())
    meta = json.loads((tmp_path / "with" / "run.json").read_text(encoding="utf-8"))
    for name, moment in ends.items():  # the context and run.json agree
        assert meta["clients"][name]["upcoming_end"] == moment.isoformat()
    assert ends["woodgrove"].tzinfo.key == "America/Toronto" and ends["fabrikam"].tzinfo.key == "Africa/Cairo"

    seen.clear()  # without the flag the window still follows from the period
    assert collect_module.main(argv + ["--run", str(tmp_path / "without")]) == 0
    ends = seen[0].upcoming_end
    assert set(ends) == {"woodgrove", "fabrikam"}
    assert all(isinstance(v, datetime) and v.tzinfo is not None for v in ends.values())
    meta = json.loads((tmp_path / "without" / "run.json").read_text(encoding="utf-8"))
    for name, moment in ends.items():
        assert meta["clients"][name]["upcoming_end"] == moment.isoformat()


# --------------------------------------------------------------------------- unexpected reader errors

def two_readers(monkeypatch, first, second=None):
    import collect as collect_module

    monkeypatch.setitem(collect_module.READERS, "git", first)
    monkeypatch.setitem(collect_module.CONFIGURED, "git", lambda client_cfg: True)
    if second is not None:
        monkeypatch.setitem(collect_module.READERS, "github", second)
        monkeypatch.setitem(collect_module.CONFIGURED, "github", lambda client_cfg: True)
    return collect_module


def test_unexpected_reader_error_is_a_skipped_state(monkeypatch, tmp_path, capsys):
    from ws.items import Item

    def broken(cfg, name, client_cfg, period, ctx):
        raise KeyError("boom")

    def fine(cfg, name, client_cfg, period, ctx):
        return [("t", [Item(id="x", source="github", kind="commit", start="2026-12-08T10:00:00+00:00", end=None, title="t")])]

    write_config({"woodgrove": client()})
    collect_module = two_readers(monkeypatch, broken, fine)
    run = tmp_path / "run"
    argv = ["run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "git,github", "--run", str(run)]
    assert collect_module.main(argv) == 0
    out = capsys.readouterr().out
    assert "skipped git woodgrove - error: KeyError: 'boom'" in out.splitlines()
    assert "ok github woodgrove t 1 items" in out.splitlines()
    states = json.loads((run / "sources.json").read_text(encoding="utf-8"))
    assert [s["status"] for s in states] == ["skipped", "ok"]
    assert (run / "items-github.jsonl").read_text(encoding="utf-8").strip()


def test_error_in_a_later_target_keeps_the_earlier_ones(monkeypatch, tmp_path, capsys):
    from ws.items import Item
    from ws.sources.base import TargetIterator

    def job_ok():
        return [Item(id="a", source="git", kind="commit", start="2026-12-08T10:00:00+00:00", end=None, title="t")]

    def job_bad():
        raise ValueError("odd shape")

    def reader(cfg, name, client_cfg, period, ctx):
        return TargetIterator([("one", job_ok), ("two", job_bad), ("three", job_ok)])

    def generator(cfg, name, client_cfg, period, ctx):
        yield "g1", job_ok()
        raise RuntimeError("native keyring failure")

    write_config({"woodgrove": client()})
    collect_module = two_readers(monkeypatch, reader, generator)
    argv = ["run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "git,github", "--run", str(tmp_path / "run")]
    assert collect_module.main(argv) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "ok git woodgrove one 1 items" in lines
    assert "skipped git woodgrove two - error: ValueError: odd shape" in lines
    assert "ok git woodgrove three 1 items" in lines
    assert "ok github woodgrove g1 1 items" in lines
    assert "skipped github woodgrove - error: RuntimeError: native keyring failure" in lines


def test_sources_json_survives_an_abort(monkeypatch, tmp_path, capsys):
    def fine(cfg, name, client_cfg, period, ctx):
        return [("t", [])]

    def interrupted(cfg, name, client_cfg, period, ctx):
        raise KeyboardInterrupt

    write_config({"woodgrove": client()})
    collect_module = two_readers(monkeypatch, fine, interrupted)
    run = tmp_path / "run"
    argv = ["run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "git,github", "--run", str(run)]
    with pytest.raises(KeyboardInterrupt):
        collect_module.main(argv)
    states = json.loads((run / "sources.json").read_text(encoding="utf-8"))
    assert [(s["source"], s["status"]) for s in states] == [("git", "ok")]
    assert not list(run.glob("*.tmp"))


# --------------------------------------------------------------------------- --sign-in

def graph_client_cfg():
    cfg = client()
    cfg["mailboxes"] = [
        {"name": "vg", "address": "a@woodgrove.com", "backend": "graph", "folders": ["Inbox"]},
        {"name": "desk", "address": "a@woodgrove.com", "backend": "outlook-desktop", "folders": ["Inbox"]},
    ]
    return cfg


def sign_in_seen(monkeypatch, tmp_path, *extra):
    import collect as collect_module

    seen = []

    def fake_reader(cfg, name, client_cfg, period, ctx):
        seen.append(ctx.sign_in)
        return []

    write_config({"woodgrove": graph_client_cfg()})
    monkeypatch.setitem(collect_module.READERS, "graph", fake_reader)
    argv = ["run", "--from", "2026-12-07", "--to", "2026-12-11", "--sources", "graph", "--run", str(tmp_path / "run"), *extra]
    return collect_module.main(argv), seen


def test_sign_in_without_a_value_means_every_mailbox_without_a_cache(monkeypatch, tmp_path):
    code, seen = sign_in_seen(monkeypatch, tmp_path, "--sign-in")
    assert code == 0 and seen == ["all"]


def test_sign_in_names_graph_mailboxes(monkeypatch, tmp_path):
    code, seen = sign_in_seen(monkeypatch, tmp_path, "--sign-in", "vg")
    assert code == 0 and seen == [frozenset({"vg"})]


def test_sign_in_is_off_by_default(monkeypatch, tmp_path):
    code, seen = sign_in_seen(monkeypatch, tmp_path)
    assert code == 0 and seen == [None]


def test_sign_in_rejects_names_that_are_not_graph_mailboxes(monkeypatch, tmp_path):
    from ws.cli import UsageError

    for bad in ("desk", "nope"):
        with pytest.raises(UsageError, match="graph mailbox"):
            sign_in_seen(monkeypatch, tmp_path, "--sign-in", bad)
    assert not (tmp_path / "run").exists()


# --------------------------------------------------------------------------- note edge cases

def test_note_skipped_needs_a_reason(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    before = (run / "sources.json").read_bytes()
    for extra in ([], ["--reason", "  "]):
        r = run_script("collect.py", "note", "--run", run, "--source", "jira", "--client", "woodgrove",
                       "--status", "skipped", *extra)
        assert r.returncode == 2 and "--reason" in r.stderr and "- None" not in r.stdout
    assert (run / "sources.json").read_bytes() == before


def test_note_rejects_a_sources_file_that_is_not_a_list(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    for text in ('{"a": 1}', "[1, 2]", "not json"):
        (run / "sources.json").write_text(text, encoding="utf-8")
        r = run_script("collect.py", "note", "--run", run, "--source", "jira", "--client", "woodgrove", "--status", "ok")
        assert r.returncode == 1 and r.stderr.startswith("ERROR:") and "Traceback" not in r.stderr
        assert (run / "sources.json").read_text(encoding="utf-8") == text


def test_note_default_count_is_zero(run_script, portal, tmp_path):
    write_config({"woodgrove": client([("portal", portal)])})
    run = tmp_path / "run"
    assert collect(run_script, "--run", run).returncode == 0
    r = run_script("collect.py", "note", "--run", run, "--source", "jira", "--client", "woodgrove", "--status", "ok")
    assert r.returncode == 0 and r.stdout.strip() == "ok jira woodgrove 0 items"
    states = json.loads((run / "sources.json").read_text(encoding="utf-8"))
    assert states[-1]["count"] == 0


def test_upcoming_days_zero_is_the_end_of_today(monkeypatch, tmp_path):
    import collect as collect_module

    seen = []
    monkeypatch.setitem(collect_module.READERS, "git", lambda cfg, name, client_cfg, period, ctx: seen.append(ctx) or [])
    monkeypatch.setitem(collect_module.CONFIGURED, "git", lambda client_cfg: True)
    write_config({"woodgrove": client(timezone="America/Toronto")})
    run = tmp_path / "run"
    assert collect_module.main(["run", "--period", "today", "--sources", "git", "--run", str(run), "--upcoming-days", "0"]) == 0
    end = seen[0].upcoming_end["woodgrove"]
    now = seen[0].now
    local = end.astimezone(end.tzinfo)
    assert (local.hour, local.minute, local.second) == (0, 0, 0) and end > now
    assert (end - now).total_seconds() <= 24 * 3600 + 3600
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    assert meta["clients"]["woodgrove"]["upcoming_end"] == end.isoformat()


# --------------------------------------------------------------------------- the upcoming flag

def test_meetings_after_now_get_the_upcoming_flag_whatever_the_reader_did(monkeypatch, tmp_path):
    import collect as collect_module
    from datetime import timedelta
    from ws.items import Item, read_items

    def reader(cfg, name, client_cfg, period, ctx):
        def meeting(id, offset, **kw):
            start = ctx.now + timedelta(minutes=offset)
            return Item(id=id, source="graph", kind="meeting", start=start.isoformat(),
                        end=(start + timedelta(hours=1)).isoformat(), title=id, **kw)

        return [("t", [
            meeting("past", -120), meeting("now", 0), meeting("later", 30), meeting("tomorrow", 24 * 60),
            meeting("flagged", 60, flags=["upcoming", "important"]),
            Item(id="mail", source="graph", kind="email_sent", start=(ctx.now + timedelta(minutes=30)).isoformat(),
                 end=None, title="mail"),
        ])]

    write_config({"woodgrove": client()})
    monkeypatch.setitem(collect_module.READERS, "git", reader)
    monkeypatch.setitem(collect_module.CONFIGURED, "git", lambda client_cfg: True)
    run = tmp_path / "run"
    # --to far ahead: the period reaches into the future, so the flag cannot come from the period
    argv = ["run", "--from", "2026-12-07", "--to", "2099-01-01", "--sources", "git", "--run", str(run)]
    assert collect_module.main(argv) == 0
    flags = {i.id: i.flags for i in read_items(run / "items-git.jsonl")}
    assert flags == {
        "past": [], "now": [], "later": ["upcoming"], "tomorrow": ["upcoming"],
        "flagged": ["upcoming", "important"], "mail": [],
    }
