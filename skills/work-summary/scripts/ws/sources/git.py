"""The git reader: commits you authored, from the local repos of a client."""

import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from ws.items import Item, bare_address, extract_refs, in_period
from ws.period import Period
from ws.sources.base import (
    RunContext,
    SourceState,
    SourceUnavailable,
    TargetIterator,
    TargetUnavailable,
)

GIT_TIMEOUT_SECONDS = 300
_FORMAT = "%x1e%H%x1f%aI%x1f%ae%x1f%s%x1f%S"
_FILES_RE = re.compile(r"(\d+) files? changed")
_INSERTIONS_RE = re.compile(r"(\d+) insertions?\(\+\)")
_DELETIONS_RE = re.compile(r"(\d+) deletions?\(-\)")


def configured(client_cfg: dict) -> bool:
    return bool(client_cfg.get("repos"))


def _author_set(client_cfg: dict) -> set[str]:
    return {
        bare_address(e) or e.strip().lower()
        for e in client_cfg.get("author_emails") or []
        if isinstance(e, str) and e.strip()
    }


def parse_git_log(
    text: str, repo_name: str, client: str, authors: set[str], period: Period
) -> list[Item]:
    """Items for the commits in `git log` output that `authors` wrote inside the period.

    The period is applied to the author date, which `--since` (a commit-date filter) does not do.
    Authors are matched case-insensitively; a hash appears once.
    """
    wanted = {a.lower() for a in authors}
    seen: set[str] = set()
    items: list[Item] = []
    for record in text.split("\x1e"):
        if not record.strip():
            continue
        head, _, stat = record.partition("\n")
        fields = [f.strip() for f in head.split("\x1f")]
        if len(fields) != 5:
            continue
        commit, author_date, email, subject, ref = fields
        if not commit or commit in seen or email.lower() not in wanted:
            continue
        try:
            when = datetime.fromisoformat(author_date)
        except ValueError:
            continue
        if when.tzinfo is None:
            continue
        seen.add(commit)
        files = _FILES_RE.search(stat)
        added = _INSERTIONS_RE.search(stat)
        removed = _DELETIONS_RE.search(stat)
        address = bare_address(email)
        item = Item(
            id=f"git:{client}:{repo_name}:{commit[:12]}",
            source="git",
            kind="commit",
            start=when.astimezone(period.tz).isoformat(),
            end=None,
            title=subject,
            detail=(
                f"{files.group(1) if files else 0} files, "
                f"+{added.group(1) if added else 0} -{removed.group(1) if removed else 0}"
            ),
            client=client,
            project=repo_name,
            people=[address] if address else [],
            refs=extract_refs(subject, ref),
        )
        if in_period(item, period):
            items.append(item)
    items.sort(key=lambda i: i.start)
    return items


def _git_env(folder: Path) -> dict:
    """The environment for git: no prompts, no climbing into a parent repo, and the C locale, so the
    error texts matched below (`not a git repository`) are English whatever the machine's language."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=str(folder.resolve().parent))
    env["LC_ALL"] = "C"
    env["LANGUAGE"] = "C"
    return env


def _git_error(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    text = lines[0] if lines else "git failed"
    return text[len("fatal: "):] if text.startswith("fatal: ") else text


def _repo_problem(path: str) -> str | None:
    """Why the folder is not a usable repo (the reasons `read_repo` gives), or None when it is one."""
    folder = Path(path).expanduser()
    if not folder.is_dir():
        return f"path not found: {folder}"
    env = _git_env(folder)
    try:
        result = subprocess.run(
            ["git", "-C", str(folder), "rev-parse", "--git-dir"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, env=env, timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return f"git timed out after {GIT_TIMEOUT_SECONDS}s"
    except OSError as exc:
        return f"cannot run git: {exc}"
    if result.returncode == 0:
        return None
    if "not a git repository" in result.stderr:
        return "not a git repo"
    return _git_error(result.stderr)


def probe(cfg: dict, client: str, client_cfg: dict) -> list[SourceState]:
    """Ready when git is installed, author emails are set, and each repo path is a repo."""
    def skipped(target: str, reason: str) -> SourceState:
        return SourceState("git", client, target, "skipped", 0, reason)

    if shutil.which("git") is None:
        return [skipped("", "git is not installed")]
    if not _author_set(client_cfg):
        return [skipped("", "no author emails configured")]
    states = []
    for repo in client_cfg.get("repos") or []:
        problem = _repo_problem(repo["path"])
        states.append(
            SourceState("git", client, repo["name"], "ok") if problem is None else skipped(repo["name"], problem)
        )
    return states


def read_repo(
    repo_name: str, path: str, client: str, authors: set[str], period: Period
) -> list[Item]:
    """The client's commits in one repo. Raises TargetUnavailable when the repo cannot be read."""
    folder = Path(path).expanduser()
    if not folder.is_dir():
        raise TargetUnavailable(repo_name, f"path not found: {folder}")
    since = (period.start - timedelta(days=1)).isoformat()
    env = _git_env(folder)  # the repo must be the folder itself: git never climbs into a parent repo
    command = [
        "git", "-C", str(folder), "log", "--all", "--source", "--no-merges",
        f"--pretty=format:{_FORMAT}", "--shortstat", f"--since={since}",
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, env=env, timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise TargetUnavailable(repo_name, f"git log timed out after {GIT_TIMEOUT_SECONDS}s") from None
    except OSError as exc:
        raise TargetUnavailable(repo_name, f"cannot run git: {exc}") from exc
    if result.returncode != 0:
        stderr = result.stderr  # `--all` makes a repo with no commits succeed with no output
        if "not a git repository" in stderr:
            raise TargetUnavailable(repo_name, "not a git repo")
        raise TargetUnavailable(repo_name, _git_error(stderr))
    return parse_git_log(result.stdout, repo_name, client, authors, period)


def _distinct_folders(repos: list[dict]) -> list[dict]:
    """The repos with a second one on an already-listed folder left out, so one folder is read once."""
    seen: set[str] = set()
    distinct: list[dict] = []
    for repo in repos:
        key = os.path.normcase(str(Path(repo["path"]).expanduser().resolve()))
        if key in seen:
            continue
        seen.add(key)
        distinct.append(repo)
    return distinct


def collect_git(
    cfg: dict, client: str, client_cfg: dict, period: Period, ctx: RunContext
) -> TargetIterator:
    if shutil.which("git") is None:
        raise SourceUnavailable("git is not installed")
    authors = _author_set(client_cfg)
    if not authors:
        raise SourceUnavailable("no author emails configured")
    return TargetIterator(
        (repo["name"], partial(read_repo, repo["name"], repo["path"], client, authors, period))
        for repo in _distinct_folders(client_cfg.get("repos") or [])
    )
