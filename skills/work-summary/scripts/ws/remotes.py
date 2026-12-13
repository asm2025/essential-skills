"""Git remote URLs: which host, owner, and repo an `origin` points at."""

import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

GIT_TIMEOUT_SECONDS = 30
_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(?!//)(?![\\/])(\S+)$")


def _split_path(path: str) -> tuple[str, str] | None:
    parts = [p for p in path.strip().split("/") if p]
    if len(parts) != 2:
        return None
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    return (owner, repo) if owner and repo else None


def parse_remote(url: str) -> tuple[str, str, str] | None:
    """`(host, owner, repo)` for an scp-style or URL remote, or None when it has no such shape.

    The host is lowercased and the `.git` suffix, trailing slash, user, password, and port go.
    A local path, a Windows drive path, and a URL with more or fewer than two path parts are None.
    """
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text:
        return None
    if "://" in text:
        try:
            parts = urlsplit(text)
            host = parts.hostname
        except ValueError:
            return None
        if not host or parts.scheme.lower() == "file":
            return None
        pair = _split_path(parts.path)
    else:
        match = _SCP_RE.match(text)
        if not match:
            return None
        host, path = match.groups()
        if len(host) == 1:  # a drive letter, as in C:work/repo
            return None
        pair = _split_path(path)
    return (host.lower(), pair[0], pair[1]) if pair else None


_ORIGINS: dict = {}  # resolved repo folder -> origin URL or None, for the length of one run


def clear_origin_cache() -> None:
    _ORIGINS.clear()


def origin_url(repo_path) -> str | None:
    """The `origin` remote URL of the repo at the path, or None (no repo, no origin, no git).

    Remembered per folder, so the "is it configured" check and the reader of one run ask git once.
    `collect.py` clears the memory at the start of a run.
    """
    folder = Path(repo_path).expanduser()
    if not folder.is_dir():
        return None
    key = str(folder.resolve())
    if key not in _ORIGINS:
        _ORIGINS[key] = _read_origin(folder)
    return _ORIGINS[key]


def _read_origin(folder: Path) -> str | None:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C", LANGUAGE="C")
    # The repo must be the folder itself: do not let git climb into a parent repo.
    env["GIT_CEILING_DIRECTORIES"] = str(folder.resolve().parent)
    try:
        result = subprocess.run(
            ["git", "-C", str(folder), "remote", "get-url", "origin"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, env=env, timeout=GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None
