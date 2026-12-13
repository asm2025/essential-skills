"""Git remote URLs: which host, owner, and repo an `origin` points at."""

import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

GIT_TIMEOUT_SECONDS = 30
SSH_TIMEOUT_SECONDS = 5
_KNOWN_HOSTS = {  # the hosts' own SSH-over-443 names
    "github.com": "github.com",
    "ssh.github.com": "github.com",
    "bitbucket.org": "bitbucket.org",
    "altssh.bitbucket.org": "bitbucket.org",
}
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
_SSH_HOSTS: dict = {}  # SSH host or alias -> the host `ssh -G` resolves it to, for one run


def clear_origin_cache() -> None:
    _ORIGINS.clear()
    _SSH_HOSTS.clear()


def _ssh_hostname(host: str) -> str:
    """The `hostname` line of `ssh -G -- <host>` (the real host behind an alias), or the host on any failure.

    A host that starts with `-` is returned as is, with no `ssh` run.
    """
    if host.startswith("-"):  # never hand ssh something it would read as an option
        return host
    if host not in _SSH_HOSTS:
        name = host
        try:
            result = subprocess.run(
                ["ssh", "-G", "--", host],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.DEVNULL, timeout=SSH_TIMEOUT_SECONDS,
            )
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    key, _, value = line.strip().partition(" ")
                    if key.lower() == "hostname" and value.strip():
                        name = value.strip().lower()
                        break
        except (OSError, subprocess.TimeoutExpired):
            pass
        _SSH_HOSTS[host] = name
    return _SSH_HOSTS[host]


def resolve_remote(url: str) -> tuple[str, str, str] | None:
    """`parse_remote`, with the host behind an SSH alias or an SSH-over-443 name resolved.

    `ssh.github.com` is `github.com` and `altssh.bitbucket.org` is `bitbucket.org`, with no `ssh` run.
    For another host in an scp-style or `ssh://` remote, the `hostname` of `ssh -G <host>` is used
    (a `Host` alias in `~/.ssh/config`); when `ssh` fails or times out the host is kept.
    An `http(s)` remote never starts `ssh`.
    """
    parsed = parse_remote(url)
    if not parsed:
        return None
    host, owner, repo = parsed
    if host in _KNOWN_HOSTS:
        return (_KNOWN_HOSTS[host], owner, repo)
    scheme = url.strip().partition("://")[0].lower() if "://" in url else "ssh"
    if scheme.endswith("ssh") or scheme.startswith("ssh"):
        host = _ssh_hostname(host)
        host = _KNOWN_HOSTS.get(host, host)
    return (host, owner, repo)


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
