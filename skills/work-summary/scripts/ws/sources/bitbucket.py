"""The Bitbucket Cloud reader: pull requests opened, approved, and commented on, over REST, plus the
open pull requests that wait on the owner (review requested, or opened by the owner) as `upcoming` items.

Runs for the client's repos whose `origin` is on bitbucket.org in a workspace configured for the
client (`bitbucket: [{workspace, email}]`). The Atlassian API token for a workspace lives in the
OS keychain as `bitbucket:<workspace>`; requests use basic auth with the configured email.
`bb_pr_to_items` is a pure conversion; `make_session`, `fetch_all`, and `read_repo` do the HTTP.
"""

import sys
from datetime import datetime
from functools import partial

from ws.items import Item, extract_refs, in_period
from ws.keychain import KeychainUnavailable, get_secret, secret_name
from ws.period import Period
from ws.remotes import origin_url, resolve_remote
from ws.sources.base import RunContext, SourceState, TargetIterator, TargetUnavailable
from ws.sources.text import comment_detail
from ws.times import iso, to_utc_z

HOST = "bitbucket.org"
API = "https://api.bitbucket.org/2.0/"
TIMEOUT_SECONDS = 30
PAGE_LENGTH = 50
STATES = ["OPEN", "MERGED", "DECLINED", "SUPERSEDED"]
_NO_TOKEN = "no Bitbucket token for {workspace}; run auth.py bitbucket set-token {workspace}"


def configured(client_cfg: dict) -> bool:
    return bool(client_cfg.get("bitbucket"))


def _account(user) -> str:
    return str(user.get("account_id") or "") if isinstance(user, dict) else ""


def _html_link(obj) -> str | None:
    links = obj.get("links") if isinstance(obj, dict) else None
    html = links.get("html") if isinstance(links, dict) else None
    return html.get("href") if isinstance(html, dict) else None


def bb_pr_to_items(
    pr: dict, activity: list[dict], me_account_id: str, repo: str, client: str,
    period: Period | None = None,
) -> list[Item]:
    """My items on one pull request: its opening (when I wrote it), my approval, my comments.

    `activity` is the `values` of `.../pullrequests/<id>/activity`. `repo` is the config repo name.
    With a `period`, items that start outside it are dropped. Bitbucket gives no e-mail address
    for a person, so `people` stays empty.
    """
    number = pr["id"]
    title = pr.get("title") or ""
    pr_link = _html_link(pr)
    base = f"bitbucket:{client}:{repo}:pr:{number}"
    items: list[Item] = []

    def add(item: Item) -> None:
        if item.start and (period is None or in_period(item, period)):
            items.append(item)

    if _account(pr.get("author")) == me_account_id:
        add(Item(
            id=base, source="bitbucket", kind="pull_request", start=iso(pr.get("created_on")) or "",
            end=None, title=title, detail=f"state: {str(pr.get('state') or 'unknown').lower()}",
            client=client, project=repo, link=pr_link, refs=extract_refs(title, pr.get("description") or ""),
        ))
    for entry in activity:
        approval = entry.get("approval")
        if isinstance(approval, dict) and _account(approval.get("user")) == me_account_id:
            add(Item(
                id=f"{base}:approval", source="bitbucket", kind="review",
                start=iso(approval.get("date")) or "", end=None,
                title=f"Approved PR #{number}: {title}", detail="approved",
                client=client, project=repo, link=pr_link, refs=extract_refs(title),
            ))
        comment = entry.get("comment")
        if (
            isinstance(comment, dict)
            and not comment.get("deleted")
            and _account(comment.get("user")) == me_account_id
        ):
            raw = (comment.get("content") or {}).get("raw") or ""
            inline = comment.get("inline")
            path = inline.get("path") if isinstance(inline, dict) else None
            add(Item(
                id=f"{base}:comment:{comment['id']}", source="bitbucket", kind="review",
                start=iso(comment.get("created_on")) or "", end=None,
                title=f"Review comment on PR #{number}: {title}",
                detail=comment_detail(path, raw),
                client=client, project=repo, link=_html_link(comment) or pr_link,
                refs=extract_refs(title, raw),
            ))
    return items


def make_session(email: str, token: str):
    """A `requests` session that signs every call with basic auth (email, API token)."""
    import requests

    session = requests.Session()
    session.auth = (email, token)
    session.headers["Accept"] = "application/json"
    return session


class BitbucketError(Exception):
    """A Bitbucket call failed; the message never holds the token."""


def _get(session, url: str, params=None) -> dict:
    try:
        response = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
    except Exception as exc:  # requests.RequestException and its kin
        raise BitbucketError(f"cannot reach Bitbucket ({type(exc).__name__})") from None
    status = response.status_code
    if status in (401, 403):
        raise BitbucketError(f"Bitbucket rejected the email and token (HTTP {status})")
    if status == 404:
        raise BitbucketError("not found on Bitbucket (HTTP 404)")
    if status != 200:
        raise BitbucketError(f"Bitbucket answered HTTP {status}")
    try:
        data = response.json()
    except ValueError:
        raise BitbucketError("Bitbucket returned something that is not JSON") from None
    if not isinstance(data, dict):
        raise BitbucketError("Bitbucket returned an unexpected answer")
    return data


def fetch_all(get, url: str, params=None) -> list:
    """Every `values` entry of a paged call, following `next` links.

    `get(url, params=None)` returns the decoded JSON of one page. A `next` link already carries
    its query, so only the first call gets `params`.
    """
    values: list = []
    page = get(url, params)
    while True:
        values.extend(page.get("values") or [])
        next_url = page.get("next")
        if not next_url:
            return values
        if not isinstance(next_url, str) or not next_url.startswith(API):
            # The session carries the credentials: never follow a link that leaves the API.
            raise BitbucketError("Bitbucket gave a next-page link outside its API; not followed")
        page = get(next_url, None)


def _quoted(value: str) -> str:
    """`value` as a string literal of the Bitbucket filter language."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def open_pr_item(pr: dict, repo: str, client: str, now: datetime, review_requested: bool) -> Item:
    """An open pull request that waits on me, ahead of the run: no hours, never merged.

    `review_requested` is a pull request someone asked me to review; otherwise it is one I opened.
    Raises BitbucketError for a row without an `id` or with a `title` that is neither text nor null.
    """
    number = pr.get("id")
    if number is None:
        raise BitbucketError("Bitbucket listed a pull request without an id")
    if pr.get("title") is not None and not isinstance(pr["title"], str):
        raise BitbucketError(f"Bitbucket listed pull request #{number} with a title that is not text")
    title = pr.get("title") or ""
    base = f"bitbucket:{client}:{repo}:pr:{number}"
    if review_requested:
        item_id = f"{base}:review-requested"
        item_title = f"Review requested: PR #{number}: {title}"
        detail = "state: open; review requested"
    else:
        item_id = base
        item_title = title
        detail = "state: open"
    return Item(
        id=item_id, source="bitbucket", kind="pull_request", start=now.isoformat(), end=None,
        title=item_title, detail=detail, client=client, project=repo, link=_html_link(pr),
        refs=extract_refs(title), flags=["upcoming"],
    )


def _review_owed(participants, me: str) -> bool:
    """True unless my participant entry has approved or requested changes."""
    for entry in participants if isinstance(participants, list) else []:
        if isinstance(entry, dict) and _account(entry.get("user")) == me:
            return not entry.get("approved") and entry.get("state") != "changes_requested"
    # The listing matched me as a reviewer, so no entry means nothing given yet. If Bitbucket silently
    # ignored the reviewer filter, every open pull request would read "Review requested"; verification
    # entry 1 of docs/plans/5. Work Summary Action Items and Focus-verification.md checks that on a
    # real workspace, so do not flip this before it is answered.
    return True


def _read_ahead(get, base: str, repo: str, client: str, me: str, now: datetime) -> dict[str, Item]:
    """The open pull requests that wait on me. Raises BitbucketError when a listing fails or is malformed."""
    found: dict[str, Item] = {}
    who = _quoted(me)
    listing = {"pagelen": PAGE_LENGTH, "fields": "+values.participants"}
    for pr in fetch_all(get, base, dict(listing, q=f'state = "OPEN" AND reviewers.account_id = {who}')):
        if not isinstance(pr, dict):
            raise BitbucketError("Bitbucket listed a pull request that is not an object")
        item = open_pr_item(pr, repo, client, now, review_requested=True)
        participants = pr.get("participants")
        if participants is None:
            # The collection may leave `participants` out (it is documented as omitted by default);
            # the pull request by id always carries it.
            try:
                participants = get(f"{base}/{pr['id']}", None).get("participants")
            except BitbucketError as exc:
                raise BitbucketError(f"PR #{pr['id']}: {exc}") from exc
        if _review_owed(participants, me):
            found.setdefault(item.id, item)
    for pr in fetch_all(get, base, dict(listing, q=f'state = "OPEN" AND author.account_id = {who}')):
        if not isinstance(pr, dict):
            raise BitbucketError("Bitbucket listed a pull request that is not an object")
        item = open_pr_item(pr, repo, client, now, review_requested=False)
        found.setdefault(item.id, item)
    return found


def read_repo(
    repo: str, workspace: str, slug: str, client: str, session, me: str, period: Period,
    now: datetime | None = None,
) -> list[Item]:
    """The client's Bitbucket items in one repo. Raises TargetUnavailable when a call fails.

    With `now`, the open pull requests that wait on me are read too, as `upcoming` items starting
    at `now`; a failure there costs those items only, never the period's.
    """
    def get(url, params=None):
        return _get(session, url, params)

    base = f"{API}repositories/{workspace}/{slug}/pullrequests"
    params = {
        "q": f"updated_on >= {to_utc_z(period.start, fraction=True)}",
        "state": STATES,
        "sort": "-updated_on",
        "pagelen": PAGE_LENGTH,
    }
    items: dict[str, Item] = {}
    try:
        for pr in fetch_all(get, base, params):
            activity = fetch_all(get, f"{base}/{pr['id']}/activity", {"pagelen": PAGE_LENGTH})
            for item in bb_pr_to_items(pr, activity, me, repo, client, period):
                items.setdefault(item.id, item)
    except BitbucketError as exc:
        raise TargetUnavailable(repo, str(exc)) from exc
    if now is not None:
        try:
            ahead = _read_ahead(get, base, repo, client, me, now)
        except BitbucketError as exc:
            print(f"WARNING: bitbucket could not read the open pull requests in {repo}: {exc}", file=sys.stderr)
        else:
            for item_id, item in ahead.items():
                items.setdefault(item_id, item)  # a pull request the period read holds keeps its item
    return sorted(items.values(), key=lambda i: (i.start, i.id))


def _account_id(session, workspace: str, repo: str) -> str:
    try:
        who = _get(session, f"{API}user")
    except BitbucketError as exc:
        raise TargetUnavailable(repo, f"{exc} for workspace {workspace}") from exc
    account = who.get("account_id")
    if not account:
        raise TargetUnavailable(repo, f"Bitbucket gave no account for workspace {workspace}")
    return str(account)


def _job(repo, workspace, slug, client, email, period, now, state: dict) -> list[Item]:
    """Read one repo; the session and account id are made once per workspace."""
    if workspace not in state:
        try:
            token = get_secret(secret_name("bitbucket", workspace))
        except KeychainUnavailable as exc:
            raise TargetUnavailable(repo, str(exc)) from exc
        if not token:
            raise TargetUnavailable(repo, _NO_TOKEN.format(workspace=workspace))
        session = make_session(email, token)
        state[workspace] = (session, _account_id(session, workspace, repo))
    session, me = state[workspace]
    return read_repo(repo, workspace, slug, client, session, me, period, now=now)


def probe(cfg: dict, client: str, client_cfg: dict) -> list[SourceState]:
    """Ready for each configured workspace that has a token in the keychain. Nothing is sent."""
    states = []
    for entry in client_cfg.get("bitbucket") or []:
        workspace = entry["workspace"]
        try:
            token = get_secret(secret_name("bitbucket", workspace))
        except KeychainUnavailable as exc:
            states.append(SourceState("bitbucket", client, workspace, "skipped", 0, str(exc)))
            continue
        if token:
            states.append(SourceState("bitbucket", client, workspace, "ok"))
        else:
            states.append(SourceState(
                "bitbucket", client, workspace, "skipped", 0, _NO_TOKEN.format(workspace=workspace)
            ))
    return states


def collect_bitbucket(
    cfg: dict, client: str, client_cfg: dict, period: Period, ctx: RunContext
) -> TargetIterator:
    emails = {
        entry["workspace"].lower(): (entry["workspace"], entry["email"])
        for entry in client_cfg.get("bitbucket") or []
    }
    state: dict = {}
    jobs = []
    seen: set = set()  # two config repos with one origin are read once
    for repo in client_cfg.get("repos") or []:
        url = origin_url(repo["path"])
        parsed = resolve_remote(url) if url else None
        if not parsed or parsed[0] != HOST or parsed[1].lower() not in emails:
            continue
        if (parsed[1].lower(), parsed[2].lower()) in seen:
            continue
        seen.add((parsed[1].lower(), parsed[2].lower()))
        workspace, email = emails[parsed[1].lower()]
        job = partial(_job, repo["name"], workspace, parsed[2], client, email, period, ctx.now, state)
        jobs.append((repo["name"], job))
    if not jobs:
        # No repo reads from a configured workspace: the source is still read, and finds nothing.
        jobs = [("", list)]
    return TargetIterator(jobs)
