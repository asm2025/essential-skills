"""Markdown to Outlook-friendly HTML: the conversion shared by md2clip and work-summary.

The canonical copy is skills/md2clip/scripts/mdhtml.py. work-summary carries a
byte-identical copy at skills/work-summary/scripts/ws/mdhtml.py: edit the md2clip
copy and copy it over (the verify skills check that the two match).

Standard library plus markdown-it-py, mdit-py-plugins, and linkify-it-py only. When one
of them is missing, the ImportError carries its pip name in `package` (see PACKAGES); the
caller words the message.
"""

from __future__ import annotations

import base64
import html as htmllib
import mimetypes
import re
import struct
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

# Import name to pip package, for the third-party packages this module needs.
PACKAGES = {"markdown_it": "markdown-it-py", "mdit_py_plugins": "mdit-py-plugins", "linkify_it": "linkify-it-py"}

try:
    import linkify_it  # noqa: F401  (markdown-it-py's linkify option needs it at render time)
    from markdown_it import MarkdownIt
    from mdit_py_plugins.tasklists import tasklists_plugin
except ImportError as _exc:
    _exc.package = PACKAGES.get((_exc.name or "").split(".")[0])
    raise

# ---------------------------------------------------------------------------
# Styling (all inline: Outlook's Word rendering engine ignores most <style> CSS)
# ---------------------------------------------------------------------------
FONT = "font-family: Calibri, Arial, sans-serif; font-size: 11pt;"

STYLES = {
    "table": f"border-collapse: collapse; {FONT} margin: 6px 0;",
    "th": ("background-color: #4472C4; color: #FFFFFF; font-weight: bold; "
           "padding: 6px 12px; border: 1px solid #2F528F; text-align: left;"),
    "td": "padding: 6px 12px; border: 1px solid #BDD7EE; vertical-align: top;",
    "h1": "font-family: Calibri, Arial, sans-serif; font-size: 18pt; color: #1F3864; margin: 12px 0 6px 0;",
    "h2": "font-family: Calibri, Arial, sans-serif; font-size: 15pt; color: #2F5496; margin: 10px 0 6px 0;",
    "h3": "font-family: Calibri, Arial, sans-serif; font-size: 13pt; color: #2F5496; margin: 8px 0 4px 0;",
    "h4": "font-family: Calibri, Arial, sans-serif; font-size: 12pt; color: #2F5496; margin: 8px 0 4px 0;",
    "h5": "font-family: Calibri, Arial, sans-serif; font-size: 11pt; color: #2F5496; margin: 6px 0 4px 0;",
    "h6": "font-family: Calibri, Arial, sans-serif; font-size: 11pt; color: #595959; margin: 6px 0 4px 0;",
    "p": f"{FONT} margin: 0 0 8px 0;",
    "li": FONT,
    "pre": ("background-color: #F2F2F2; border: 1px solid #D9D9D9; padding: 8px; "
            "font-family: Consolas, 'Courier New', monospace; font-size: 10pt; white-space: pre-wrap;"),
    "code": "background-color: #F2F2F2; font-family: Consolas, 'Courier New', monospace; font-size: 10pt;",
    "blockquote": "border-left: 4px solid #BDD7EE; margin: 6px 0; padding: 4px 12px; color: #404040;",
    "a": "color: #0563C1; text-decoration: underline;",
}
ALT_ROW_BG = "background-color: #DEEAF6;"   # applied to every 2nd body row
TABLE_ATTRS = ' border="1" cellspacing="0" cellpadding="6"'

# A tag's attributes, where quoted values may contain ">".
_ATTRS = r"""(\s(?:[^'">]|"[^"]*"|'[^']*')*)?"""
_OPEN_TAG = re.compile(r"<(%s)%s>" % ("|".join(STYLES), _ATTRS), re.IGNORECASE)
_TD_TAG = re.compile(r"<td%s>" % _ATTRS, re.IGNORECASE)
# One attribute (name, optional value) of a tag's attribute text. Scanning attribute by attribute keeps a
# `style='...'` inside another attribute's quoted value (a link title) from being taken for the style attribute.
_ATTR = re.compile(r"""\s+([^\s"'>/=]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+))?""")
_INPUT_TAG = re.compile(r"<input\b%s>\s?" % _ATTRS, re.IGNORECASE)
_WEB_LINK = re.compile(r"(?:https?|mailto):", re.IGNORECASE)
_QUOTED = re.compile(r""""[^"]*"|'[^']*'""")


def _merge_style(attrs: str, style: str) -> str:
    """Return tag attributes with `style` added (existing style values win)."""
    attrs = attrs or ""
    for m in _ATTR.finditer(attrs):
        if m.group(1).lower() == "style":
            existing = m.group(2) or ""
            if existing[:1] in ("\"", "'") and existing[-1:] == existing[:1] and len(existing) >= 2:
                existing = existing[1:-1]  # only the one outer pair of quotes, not a quoted font name's
            existing = existing.strip()
            existing = existing.replace('"', "'")  # it moves into a double-quoted value
            if existing and not existing.endswith(";"):
                existing += ";"
            return attrs[:m.start()] + f' style="{style} {existing}"' + attrs[m.end():]
    return f'{attrs} style="{style}"'


def _stripe_tbody(match: re.Match) -> str:
    """Add an alternating background to the <td> cells of every 2nd row."""
    rows = re.split(r"(?=<tr[\s>])", match.group(0))
    out, idx = [], 0
    for chunk in rows:
        if chunk.startswith("<tr"):
            if idx % 2 == 1:
                chunk = _TD_TAG.sub(lambda m: f"<td{_merge_style(m.group(1), ALT_ROW_BG)}>", chunk)
            idx += 1
        out.append(chunk)
    return "".join(out)


def _checkbox(m: re.Match) -> str:
    """Replace a checkbox <input> (which rich-text apps drop) with ☑ or ☐."""
    attrs = m.group(1) or ""
    if not re.search(r"""\stype\s*=\s*["']?checkbox\b""", attrs, re.IGNORECASE):
        return m.group(0)
    return "☑ " if re.search(r"\schecked\b", _QUOTED.sub("", attrs), re.IGNORECASE) else "☐ "


def style_html(html: str) -> str:
    """Apply Outlook-friendly inline styles to rendered HTML."""
    html = _INPUT_TAG.sub(_checkbox, html)
    html = re.sub(r"<tbody>.*?</tbody>", _stripe_tbody, html, flags=re.DOTALL | re.IGNORECASE)

    def repl(m: re.Match) -> str:
        tag, attrs = m.group(1).lower(), m.group(2) or ""
        if tag == "table":
            attrs = TABLE_ATTRS + attrs
        return f"<{m.group(1)}{_merge_style(attrs, STYLES[tag])}>"

    return _OPEN_TAG.sub(repl, html)


def render_markdown(md_text: str, breaks: bool, *, raw_html: bool = True, images: bool = True,
                    web_links_only: bool = False) -> str:
    """Render Markdown to unstyled HTML (CommonMark plus tables, strikethrough, links, task lists).

    raw_html=False escapes raw HTML in the Markdown as text. images=False turns the image
    syntax into plain text. web_links_only=True links only http, https, and mailto addresses.
    All three are for text other people wrote.
    """
    md_text = md_text.replace("\0", "").replace("\r\n", "\n").replace("\r", "\n")
    md = (MarkdownIt("commonmark", {"breaks": breaks, "linkify": True, "html": raw_html})
          .enable(["table", "strikethrough", "linkify"])
          .use(tasklists_plugin))
    if not images:
        md.disable("image")
    # Link only text with a scheme (https://, mailto:): fuzzy matching would turn
    # file names such as SKILL.md or setup.py into web links (.md and .py are TLDs).
    md.linkify.set({"fuzzy_link": False})
    if web_links_only:
        # Text other people wrote links only to the web or a mail address: a drive path, a `//host/share`
        # (which Outlook would open over SMB), and a relative path are shown as text.
        md.validateLink = lambda url: _WEB_LINK.match(url.strip()) is not None
    elif images:
        default_validate = md.validateLink
        # markdown-it rejects file: URLs by default; local image links use them.
        md.validateLink = lambda url: url.strip().lower().startswith("file:") or default_validate(url)
    return md.render(md_text)


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------
_IMG_TAG = re.compile(r"<img\b%s>" % _ATTRS, re.IGNORECASE)
_SRC_ATTR = re.compile(r"""(\ssrc\s*=\s*)("[^"]*"|'[^']*'|[^\s"'>]+)""", re.IGNORECASE)
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
# Fixed types for common images: on Windows, mimetypes reads the registry, which varies by machine.
_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                ".webp": "image/webp", ".svg": "image/svg+xml", ".bmp": "image/bmp"}


def _exif_orientation(app1: bytes) -> int:
    """Return the EXIF Orientation (1-8) from a JPEG APP1 segment body, or 1."""
    if not app1.startswith(b"Exif\0\0"):
        return 1
    tiff = app1[6:]
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if not order or len(tiff) < 8:
        return 1
    ifd = struct.unpack(order + "I", tiff[4:8])[0]
    if ifd + 2 > len(tiff):
        return 1
    count = struct.unpack(order + "H", tiff[ifd:ifd + 2])[0]
    for i in range(count):
        entry = tiff[ifd + 2 + 12 * i:ifd + 14 + 12 * i]
        if len(entry) < 12:
            break
        if struct.unpack(order + "H", entry[:2])[0] == 0x0112:
            return struct.unpack(order + "H", entry[8:10])[0]
    return 1


def image_size(path: Path) -> tuple[int, int] | None:
    """Return the displayed (width, height) of a PNG, GIF, or JPEG from its header, else None.

    JPEG sizes honor the EXIF orientation, so a rotated phone photo reports its upright size.
    Sizing is best effort: a short or damaged header gives None.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(26)
            if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR" and len(head) >= 24:
                return struct.unpack(">II", head[16:24])
            if head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 10:
                return struct.unpack("<HH", head[6:10])
            if head[:2] != b"\xff\xd8":
                return None
            f.seek(2)
            orientation = 1
            while True:
                byte = f.read(1)
                while byte and byte != b"\xff":
                    byte = f.read(1)
                while byte == b"\xff":
                    byte = f.read(1)
                if not byte:
                    return None
                marker = byte[0]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    continue  # markers without a length
                seg = f.read(2)
                if len(seg) < 2:
                    return None
                length = struct.unpack(">H", seg)[0]
                if length < 2:
                    return None
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    data = f.read(5)
                    if len(data) < 5:
                        return None
                    h, w = struct.unpack(">HH", data[1:5])
                    return (h, w) if 5 <= orientation <= 8 else (w, h)
                if marker == 0xE1 and orientation == 1:
                    body = f.read(length - 2)
                    orientation = _exif_orientation(body)
                else:
                    f.seek(length - 2, 1)
    except (OSError, struct.error):
        return None


def _local_path(src: str, base_dir: Path) -> tuple[Path | None, str]:
    """Return (the local file an <img> src points at or None for web URLs, the path as text)."""
    unescaped = htmllib.unescape(src)
    if unescaped.lower().startswith("file:"):
        raw = url2pathname(urlparse(unescaped).path)
        return Path(raw), raw
    raw = unquote(unescaped)
    if not raw or (_URL_SCHEME.match(raw) and not _DRIVE.match(raw)):
        return None, raw
    path = Path(raw)
    return (path if path.is_absolute() or _DRIVE.match(raw) else base_dir / path), raw


def rewrite_images(html: str, base_dir: Path, mode: str, img_width: int) -> tuple[str, list[str]]:
    """Point local <img> sources at file:/// URLs (mode "link") or embed them (mode "embed").

    Large local images get width/height attributes capping them at img_width pixels,
    unless the tag already sets a size. Returns (html, warnings).
    """
    warnings: list[str] = []

    def repl(m: re.Match) -> str:
        tag = m.group(0)
        sm = _SRC_ATTR.search(tag)
        if not sm:
            return tag
        path, shown = _local_path(sm.group(2).strip("\"'"), base_dir)
        if path is None:
            return tag
        if not path.is_file():
            warnings.append(f"WARNING: image not found: {shown}")
            return tag
        if mode == "embed":
            try:
                data = path.read_bytes()
            except OSError as exc:
                warnings.append(f"WARNING: image not readable: {shown} ({exc.strerror or exc})")
                return tag
            mime = (_IMAGE_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
                    or "application/octet-stream")
            new_src = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
        else:
            new_src = path.resolve().as_uri()
        tag = tag[:sm.start(2)] + '"' + htmllib.escape(new_src) + '"' + tag[sm.end(2):]
        has_size = re.search(r"\s(width|height)\s*=", _QUOTED.sub('""', tag), re.IGNORECASE)
        if img_width > 0 and not has_size:
            size = image_size(path)
            if size and size[0] > img_width:
                w, h = size
                attrs = f' width="{img_width}" height="{round(h * img_width / w)}"'
                tag = re.sub(r"\s*/?>$", lambda e: attrs + e.group(0), tag, count=1)
        return tag

    return _IMG_TAG.sub(repl, html), warnings


def markdown_to_fragment(md_text: str, *, breaks: bool, base_dir: Path, image_mode: str,
                         img_width: int, raw_html: bool = True, images: bool = True,
                         web_links_only: bool = False) -> tuple[str, list[str]]:
    """Convert Markdown to a styled HTML fragment. Returns (fragment, warnings).

    images=False leaves local files alone, so the fragment does not depend on base_dir.
    """
    html = style_html(render_markdown(md_text, breaks, raw_html=raw_html, images=images,
                                      web_links_only=web_links_only))
    warnings: list[str] = []
    if images:
        html, warnings = rewrite_images(html, base_dir, image_mode, img_width)
    return f'<div style="{FONT}">\n{html}</div>\n', warnings


def html_document(fragment: str) -> str:
    """Wrap a fragment in a complete UTF-8 HTML document."""
    return ('<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8">\n</head>\n<body>\n'
            f"{fragment}</body>\n</html>\n")
