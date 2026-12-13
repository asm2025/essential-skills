"""Real git repositories for the tests: init, commit with fixed authors and dates, run git."""

import os
import subprocess

ME = "alex.morgan@woodgrove.com"


def git(repo, *args, env=None):
    base = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    base.update(env or {})
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", env=base,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def init(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    return path


_counter = [0]


def commit(repo, subject, when="2026-12-08T10:00:00+00:00", email=ME, committed=None, lines=1):
    _counter[0] += 1
    (repo / f"file{_counter[0]}.txt").write_text("x\n" * lines, encoding="utf-8")
    git(repo, "add", "-A")
    env = {
        "GIT_AUTHOR_NAME": "Test Author", "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_NAME": "Test Committer", "GIT_COMMITTER_EMAIL": "committer@example.com",
        "GIT_COMMITTER_DATE": committed or when,
    }
    git(repo, "commit", "-q", "-m", subject, env=env)
    return git(repo, "rev-parse", "HEAD")
