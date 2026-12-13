"""The report as an email body: the `.html` output of render.py, and the body of an Outlook draft.

Imports `ws.mdhtml`, which needs markdown-it-py, mdit-py-plugins, and linkify-it-py; render.py imports
this module only in the code paths that need it, and an ImportError reaches it from here.
"""

from pathlib import Path

from ws.mdhtml import html_document, markdown_to_fragment


def email_fragment(markdown: str) -> str:
    """The styled HTML fragment for a report's Markdown. Report text is untrusted, so raw HTML in it
    comes out as text and an image or `file:` link is never made. `base_dir` is unused without images, so
    the same Markdown always gives the same string, whatever the working folder."""
    return markdown_to_fragment(markdown, breaks=False, base_dir=Path("."), image_mode="link", img_width=0,
                                raw_html=False, images=False)[0]


def email_document(markdown: str) -> str:
    """The fragment inside a complete UTF-8 HTML document."""
    return html_document(email_fragment(markdown))
