"""Save a report email as a draft in one classic Outlook account, with its signature below the report.

Over COM, as `ws/sources/outlook_com.py` does. This module never sends: the owner reviews the
draft in the window it leaves open and sends it from Outlook.
"""

from __future__ import annotations

import re

from ws.cli import RuntimeFailure
from ws.sources import outlook_com
from ws.sources.base import SourceUnavailable

_DRAFTS_FOLDER = 16  # olFolderDrafts
_MAIL_ITEM = 0  # olMailItem
# A `>` inside a quoted attribute value does not end the tag.
_BODY_OPEN = re.compile(r"""<body\b(?:[^>"']|"[^"]*"|'[^']*')*>""", re.IGNORECASE)


def insert_above_signature(html_body: str, fragment: str) -> str:
    """`fragment` right after the first opening `<body ...>` tag; alone when there is none."""
    match = _BODY_OPEN.search(html_body)
    if match is None:
        return fragment
    return html_body[: match.end()] + fragment + html_body[match.end() :]


def save_draft(address: str, subject: str, to: list[str], cc: list[str], fragment: str) -> None:
    """Save a draft in `address`'s own Drafts folder and leave it open on screen.

    Raises RuntimeFailure when Outlook is unavailable, no account has `address`, or Outlook
    refuses a step (always one line).
    """
    try:
        namespace = outlook_com._open_namespace()
    except SourceUnavailable as exc:
        raise RuntimeFailure(f"drafts need classic Outlook on Windows: {exc}") from None
    try:
        account = outlook_com._find_account(namespace, address)
        if account is None:
            raise RuntimeFailure(f"add {address} to classic Outlook")
        # The account's own store, not the profile's default one.
        drafts = account.DeliveryStore.GetDefaultFolder(_DRAFTS_FOLDER)
        mail = drafts.Items.Add(_MAIL_ITEM)
        mail.SendUsingAccount = account
        # Outlook adds the account's signature only when the item is displayed.
        mail.Display(False)
        mail.HTMLBody = insert_above_signature(mail.HTMLBody, fragment)
        mail.Subject = subject
        mail.To = "; ".join(to)
        mail.CC = "; ".join(cc)
        mail.Save()
    except (*outlook_com._com_errors(), AttributeError, OSError) as exc:
        message = " ".join(str(exc).split()) or type(exc).__name__
        raise RuntimeFailure(f"Outlook error: {message}") from None
