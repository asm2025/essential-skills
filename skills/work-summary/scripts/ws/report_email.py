"""The report as an email body: the `.html` output of render.py, and the body of an Outlook draft.

Imports `ws.mdhtml`, which needs markdown-it-py, mdit-py-plugins, and linkify-it-py; render.py imports
this module only in the code paths that need it, and an ImportError reaches it from here.
"""

import re
from datetime import date
from pathlib import Path
from typing import NamedTuple

from ws.cli import UsageError
from ws.config import iter_mailboxes
from ws.items import bare_address
from ws.mdhtml import html_document, markdown_to_fragment
from ws.report import display_name


def email_fragment(markdown: str) -> str:
    """The styled HTML fragment for a report's Markdown. Report text is untrusted, so raw HTML in it
    comes out as text, an image is never made, and only web and mail addresses are linked. `base_dir`
    is unused without images, so the same Markdown always gives the same string, whatever the working
    folder."""
    return markdown_to_fragment(markdown, breaks=False, base_dir=Path("."), image_mode="link", img_width=0,
                                raw_html=False, images=False, web_links_only=True)[0]


def email_document(markdown: str) -> str:
    """The fragment inside a complete UTF-8 HTML document."""
    return html_document(email_fragment(markdown))


class Sender(NamedTuple):
    name: str
    address: str
    client: str


def _all_mailboxes(cfg: dict):
    """Every mailbox in the config as (Sender, backend), whichever client it is under, in config order."""
    for client, mb in iter_mailboxes(cfg["clients"]):
        yield Sender(mb["name"], mb["address"], client), mb.get("backend")


def _classic_mailboxes(cfg: dict) -> list[Sender]:
    return [sender for sender, backend in _all_mailboxes(cfg) if backend == "outlook-desktop"]


def _named_sender(cfg: dict, name: str) -> Sender:
    for sender, backend in _all_mailboxes(cfg):
        if sender.name == name:
            if backend != "outlook-desktop":
                raise UsageError(f"mailbox {name!r} uses the {backend!r} backend; "
                                 "drafts need classic Outlook (backend outlook-desktop)")
            return sender
    raise UsageError(f"no mailbox named {name!r} in the config")


def choose_sender(cfg: dict, selection: dict, requested: str | None) -> Sender:
    """The mailbox a draft is created in. Never guessed: `--mailbox`, else the audience's `draft_mailbox`,
    else the one mailbox address of the single client the selection covers (an audience's clients, or the
    client), else a usage error that lists the candidates so the owner chooses. The report is not
    consulted: it may list fewer clients than the selection covers. A combined report is the owner's
    alone and gets no draft."""
    if selection.get("mode") == "combined":
        raise UsageError("a combined report is the owner's alone; drafts are not made for it")
    if requested:
        return _named_sender(cfg, requested)
    if selection.get("mode") == "audience":
        draft = (cfg.get("audiences", {}).get(selection.get("name")) or {}).get("draft_mailbox")
        if draft:
            return _named_sender(cfg, draft)

    # The selection, not the report: a report may list fewer clients than the audience covers, and then the
    # choice is not obvious.
    clients = list(selection.get("levels") or {})
    if len(clients) == 1:
        own = [s for s in _classic_mailboxes(cfg) if s.client == clients[0]]
        if len({s.address.casefold() for s in own}) == 1:
            return own[0]

    candidates = _classic_mailboxes(cfg)
    if not candidates:
        raise UsageError("no classic Outlook mailbox in the config; add one with config.py mailbox add")
    lines = [f"  {s.name}  {s.address}  ({s.client})" for s in candidates]
    raise UsageError("choose the mailbox for this draft with --mailbox:\n" + "\n".join(lines))


def _report_kind(start: date, end: date) -> str:
    days = (end - start).days + 1
    # A month-to-date period counts as a month once it is longer than a week: one that ends on the 1st to
    # the 7th (days <= 7) is deliberately a Weekly report, and one past the 7th is a Monthly report.
    if start.day == 1 and (start.year, start.month) == (end.year, end.month) and days > 7:
        return "Monthly report"
    if 2 <= days <= 7:
        return "Weekly report"
    return "Report"


def default_subject(report: dict) -> str:
    """`<kind>: <clients> — <period label>`, the clients by display name in report order."""
    period = report["period"]
    kind = {"standup": "Standup", "timesheet": "Timesheet"}.get(report["type"]) or _report_kind(
        date.fromisoformat(period["start"]), date.fromisoformat(period["end"]))
    clients = ", ".join(display_name(entry["client"]) for entry in report["clients"])
    return f"{kind}: {clients} — {period['label']}"


def parse_addresses(text: str | None) -> list[str]:
    """Addresses separated by commas or semicolons, as bare lowercase addresses: empty entries skipped,
    case-folded duplicates dropped, order kept. An entry that is not an address is a usage error."""
    found: dict[str, None] = {}
    for part in re.split(r"[,;]", text or ""):
        entry = part.strip()
        if not entry:
            continue
        address = bare_address(entry)
        if address is None:
            raise UsageError(f"{entry!r} is not an email address (entries are separated by commas or semicolons, "
                             "so a display name may not contain one)")
        found.setdefault(address, None)
    return list(found)
