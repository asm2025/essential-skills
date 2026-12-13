"""The GitHub reader: pull requests, reviews, and review comments, read through `gh`, plus the open
pull requests that wait on the owner (review requested, or opened by the owner) as `upcoming` items.

Runs for the client's repos whose `origin` is on github.com. Every conversion from `gh` JSON to
items is a pure function; the one place that runs `gh` is `run_gh`.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from functools import partial

from ws.items import Item, extract_refs, in_period
from ws.period import Period
from ws.remotes import origin_url, resolve_remote
from ws.sources.base import (
    RunContext,
    SourceState,
    SourceUnavailable,
    TargetIterator,
    TargetUnavailable,
)
from ws.sources.text import comment_detail, one_line
from ws.times import iso, to_utc_z

HOST = "github.com"
GH_TIMEOUT_SECONDS = 120
SEARCH_FIELDS = "number,title,url,createdAt,closedAt,state"
SEARCH_LIMIT = "200"
AUTH_STATUS = ["auth", "status", "--hostname", HOST]  # github.com, not whichever host gh lists first
_PULL_NUMBER_RE = re.compile(r"/pulls?/(\d+)\s*$")


class GhError(Exception):
    """A `gh` call failed or returned something that is not JSON."""


def run_gh(args: list[str]) -> str:
    """Run `gh <args>` and return its stdout; raise GhError when it fails."""
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1")
    try:
        result = subprocess.run(
            ["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, env=env, timeout=GH_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise GhError(f"gh timed out after {GH_TIMEOUT_SECONDS}s") from None
    except OSError as exc:
        raise GhError(f"cannot run gh: {exc}") from exc
    if result.returncode != 0:
        lines = [ln.strip() for ln in result.stderr.splitlines() if ln.strip()]
        raise GhError(lines[0] if lines else f"gh exited with {result.returncode}")
    return result.stdout


def github_repos(client_cfg: dict) -> list[tuple[str, str]]:
    """`(config repo name, "owner/repo")` for each repo whose origin is on github.com, once each."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for repo in client_cfg.get("repos") or []:
        url = origin_url(repo["path"])
        parsed = resolve_remote(url) if url else None
        if not parsed or parsed[0] != HOST:
            continue
        slug = f"{parsed[1]}/{parsed[2]}"
        if slug.lower() in seen:
            continue
        seen.add(slug.lower())
        found.append((repo["name"], slug))
    return found


def configured(client_cfg: dict) -> bool:
    return bool(github_repos(client_cfg))


def parse_paginated(text: str) -> list:
    """The items of `gh api --paginate` output, which prints one JSON array per page."""
    decoder = json.JSONDecoder()
    items: list = []
    position = 0
    length = len(text)
    try:
        while True:
            while position < length and text[position].isspace():
                position += 1
            if position >= length:
                break
            page, position = decoder.raw_decode(text, position)
            if isinstance(page, list):
                items.extend(page)
            else:
                items.append(page)
    except ValueError:
        raise GhError("gh returned something that is not JSON") from None
    return items


def _load_list(text: str) -> list:
    try:
        data = json.loads(text) if text.strip() else []
    except ValueError:
        raise GhError("gh returned something that is not JSON") from None
    if not isinstance(data, list):
        raise GhError("gh returned an unexpected answer")
    return data


def _login(user) -> str:
    return str(user.get("login") or "").lower() if isinstance(user, dict) else ""


def _pull_number(url) -> str | None:
    match = _PULL_NUMBER_RE.search(url or "")
    return match.group(1) if match else None


def pr_to_item(pr: dict, repo: str, client: str) -> Item:
    """A pull request I opened, from a `gh search prs` result. `repo` is the config repo name."""
    title = pr.get("title") or ""
    return Item(
        id=f"github:{client}:{repo}:pr:{pr['number']}",
        source="github",
        kind="pull_request",
        start=iso(pr.get("createdAt")) or "",
        end=None,
        title=title,
        detail=f"state: {str(pr.get('state') or 'unknown').lower()}",
        client=client,
        project=repo,
        link=pr.get("url"),
        refs=extract_refs(title),
    )


def open_pr_item(pr: dict, repo: str, client: str, now: datetime, review_requested: bool) -> Item:
    """An open pull request that waits on me, ahead of the run: no hours, never merged.

    `review_requested` is a pull request someone asked me to review; otherwise it is one I opened.
    Raises GhError for a row that is not an object, has no integer `number`, or has a `title` that
    is neither a string nor null.
    """
    if not isinstance(pr, dict):
        raise GhError("gh listed a pull request that is not an object")
    number = pr.get("number")
    if not isinstance(number, int) or isinstance(number, bool):
        raise GhError("gh listed a pull request without a number")
    if pr.get("title") is not None and not isinstance(pr["title"], str):
        raise GhError(f"gh listed pull request #{number} with a title that is not text")
    title = pr.get("title") or ""
    if review_requested:
        item_id = f"github:{client}:{repo}:pr:{number}:review-requested"
        item_title = f"Review requested: PR #{number}: {title}"
        detail = "state: open; review requested"
    else:
        item_id = f"github:{client}:{repo}:pr:{number}"
        item_title = title
        detail = "state: open"
    return Item(
        id=item_id,
        source="github",
        kind="pull_request",
        start=now.isoformat(),
        end=None,
        title=item_title,
        detail=detail,
        client=client,
        project=repo,
        link=pr.get("url"),
        refs=extract_refs(title),
        flags=["upcoming"],
    )


def review_to_item(review: dict, pr: dict, repo: str, client: str) -> Item:
    """A review I gave on `pr`, from `repos/o/r/pulls/<n>/reviews`."""
    state = str(review.get("state") or "commented").lower().replace("_", " ")
    body = one_line(review.get("body"))
    title = f"Reviewed PR #{pr['number']}: {pr.get('title') or ''}"
    return Item(
        id=f"github:{client}:{repo}:review:{review['id']}",
        source="github",
        kind="review",
        start=iso(review.get("submitted_at")) or "",
        end=None,
        title=title,
        detail=f"{state}: {body}" if body else state,
        client=client,
        project=repo,
        link=review.get("html_url") or pr.get("url"),
        refs=extract_refs(pr.get("title") or "", review.get("body") or ""),
    )


def review_comment_to_item(comment: dict, repo: str, client: str) -> Item:
    """A review comment I wrote, from `repos/o/r/pulls/comments`."""
    number = _pull_number(comment.get("pull_request_url"))
    path = comment.get("path")
    return Item(
        id=f"github:{client}:{repo}:review-comment:{comment['id']}",
        source="github",
        kind="review",
        start=iso(comment.get("created_at")) or "",
        end=None,
        title=f"Review comment on PR #{number}" if number else "Review comment",
        detail=comment_detail(path, comment.get("body")),
        client=client,
        project=repo,
        link=comment.get("html_url"),
        refs=extract_refs(comment.get("body") or ""),
    )


def reviews_by(
    reviews: list[dict], pr: dict, login: str, repo: str, client: str, period: Period
) -> list[Item]:
    """The submitted reviews of `login` that fall in the period."""
    items = []
    for review in reviews:
        if _login(review.get("user")) != login.lower() or not review.get("submitted_at"):
            continue
        item = review_to_item(review, pr, repo, client)
        if item.start and in_period(item, period):
            items.append(item)
    return items


def review_comments_by(
    comments: list[dict], login: str, repo: str, client: str, period: Period
) -> list[Item]:
    """The review comments of `login` that fall in the period."""
    items = []
    for comment in comments:
        if _login(comment.get("user")) != login.lower():
            continue
        item = review_comment_to_item(comment, repo, client)
        if item.start and in_period(item, period):
            items.append(item)
    return items


def read_repo(
    repo: str, slug: str, client: str, login: str, period: Period, gh=None, now: datetime | None = None
) -> list[Item]:
    """The client's GitHub items in one repo. Raises TargetUnavailable when `gh` fails for it.

    With `now`, the open pull requests that wait on me are read too, as `upcoming` items starting
    at `now`; a failure there costs those items only, never the period's.
    """
    gh = gh or run_gh
    updated = f">={to_utc_z(period.start)}"  # no upper bound: a later update must not hide an earlier PR
    since = to_utc_z(period.start)

    def search(who: str, scope: list[str], limit_warning: str) -> list[dict]:
        text = gh([
            "search", "prs", "--repo", slug, who, "@me", *scope,
            "--limit", SEARCH_LIMIT, "--json", SEARCH_FIELDS,
        ])
        found = _load_list(text)
        if len(found) >= int(SEARCH_LIMIT):
            print(f"WARNING: {limit_warning}", file=sys.stderr)
        return found

    def search_period(who: str) -> list[dict]:
        return search(who, ["--updated", updated], (
            f"github search in {slug} hit the {SEARCH_LIMIT} result limit; "
            "pull requests of this period may be missing (read a period that starts later)"
        ))

    def search_open(who: str) -> list[dict]:
        return search(who, ["--state", "open"], (
            f"github search for open pull requests in {slug} hit the {SEARCH_LIMIT} "
            "result limit; some open pull requests may be missing"
        ))

    items: dict[str, Item] = {}
    try:
        for pr in search_period("--author"):
            item = pr_to_item(pr, repo, client)
            if item.start and in_period(item, period):
                items.setdefault(item.id, item)
        for pr in search_period("--reviewed-by"):
            reviews = parse_paginated(gh([
                "api", "--paginate", f"repos/{slug}/pulls/{pr['number']}/reviews?per_page=100",
            ]))
            for item in reviews_by(reviews, pr, login, repo, client, period):
                items.setdefault(item.id, item)
        comments = parse_paginated(gh([
            "api", "--paginate", f"repos/{slug}/pulls/comments?since={since}&per_page=100",
        ]))
        for item in review_comments_by(comments, login, repo, client, period):
            items.setdefault(item.id, item)
    except GhError as exc:
        raise TargetUnavailable(repo, str(exc)) from exc
    if now is not None:
        try:
            ahead: dict[str, Item] = {}
            for pr in search_open("--review-requested"):
                item = open_pr_item(pr, repo, client, now, review_requested=True)
                ahead.setdefault(item.id, item)
            for pr in search_open("--author"):
                item = open_pr_item(pr, repo, client, now, review_requested=False)
                ahead.setdefault(item.id, item)
        except GhError as exc:
            print(f"WARNING: github could not read the open pull requests in {repo}: {exc}", file=sys.stderr)
        else:
            for item_id, item in ahead.items():
                items.setdefault(item_id, item)  # a pull request the period read holds keeps its item
    return sorted(items.values(), key=lambda i: (i.start, i.id))


def probe(cfg: dict, client: str, client_cfg: dict) -> list[SourceState]:
    """Ready when the client has a GitHub origin, `gh` is installed, and `gh auth status` passes."""
    repos = github_repos(client_cfg)
    if not repos:
        return [SourceState("github", client, "", "skipped", 0, "no GitHub origin")]
    if shutil.which("gh") is None:
        return [SourceState("github", client, "", "skipped", 0, "gh not installed")]
    try:
        run_gh(AUTH_STATUS)
    except GhError:
        return [SourceState("github", client, "", "skipped", 0, "gh not signed in")]
    return [SourceState("github", client, repo, "ok") for repo, _ in repos]


def collect_github(
    cfg: dict, client: str, client_cfg: dict, period: Period, ctx: RunContext
) -> TargetIterator:
    if shutil.which("gh") is None:
        raise SourceUnavailable("gh not installed")
    try:
        run_gh(AUTH_STATUS)
    except GhError:
        raise SourceUnavailable("gh not signed in") from None
    try:
        login = run_gh(["api", "user", "--jq", ".login"]).strip()
    except GhError as exc:
        raise SourceUnavailable(f"cannot read the gh login: {exc}") from exc
    if not login:
        raise SourceUnavailable("gh not signed in")
    return TargetIterator(
        (repo, partial(read_repo, repo, slug, client, login, period, now=ctx.now))
        for repo, slug in github_repos(client_cfg)
    )
