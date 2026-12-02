#!/usr/bin/env python3
"""md2clip - convert Markdown to styled HTML and put it on the clipboard.

The HTML uses inline styles only, so it survives pasting into Outlook, Word,
Teams, and other rich-text apps whose renderers ignore <style> blocks.

Input (one source):
  FILE          a Markdown file (UTF-8)
  -c, --clip    the clipboard's text
  (neither)     stdin (UTF-8)

Output:
  (default)     the clipboard: HTML plus the original Markdown as plain text
  -o, --output  an HTML file; the clipboard is not touched
  --dry-run     print the clipboard payload to stdout instead

Exit codes: 0 success, 1 input/image/clipboard error, 2 usage error.
"""

from __future__ import annotations

import argparse
import base64
import html as htmllib
import mimetypes
import re
import struct
import sys
from pathlib import Path
from urllib.parse import unquote

from markdown_it import MarkdownIt
from mdit_py_plugins.tasklists import tasklists_plugin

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

_OPEN_TAG = re.compile(r"<(%s)(\s[^>]*)?>" % "|".join(STYLES), re.IGNORECASE)
_STYLE_ATTR = re.compile(r'\sstyle="([^"]*)"', re.IGNORECASE)
_CHECKBOX = re.compile(r"<input\b[^>]*\btype=\"checkbox\"[^>]*>\s?", re.IGNORECASE)


class UsageError(Exception):
    """Bad command-line combination (exit 2)."""


class InputError(Exception):
    """Missing or empty input (exit 1)."""


def _merge_style(attrs: str, style: str) -> str:
    """Return tag attributes with `style` added (existing style values win)."""
    attrs = attrs or ""
    m = _STYLE_ATTR.search(attrs)
    if m:
        existing = m.group(1).strip()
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
                chunk = re.sub(r"<td(\s[^>]*)?>",
                               lambda m: f"<td{_merge_style(m.group(1), ALT_ROW_BG)}>", chunk)
            idx += 1
        out.append(chunk)
    return "".join(out)


def _checkbox(m: re.Match) -> str:
    return "☑ " if re.search(r"\bchecked\b", m.group(0), re.IGNORECASE) else "☐ "


def style_html(html: str) -> str:
    """Apply Outlook-friendly inline styles to rendered HTML."""
    html = _CHECKBOX.sub(_checkbox, html)
    html = re.sub(r"<tbody>.*?</tbody>", _stripe_tbody, html, flags=re.DOTALL | re.IGNORECASE)

    def repl(m: re.Match) -> str:
        tag, attrs = m.group(1).lower(), m.group(2) or ""
        if tag == "table":
            attrs = TABLE_ATTRS + attrs
        return f"<{m.group(1)}{_merge_style(attrs, STYLES[tag])}>"

    return _OPEN_TAG.sub(repl, html)


def render_markdown(md_text: str, breaks: bool) -> str:
    """Render Markdown to unstyled HTML (CommonMark plus tables, strikethrough, links, task lists)."""
    md_text = md_text.replace("\0", "").replace("\r\n", "\n").replace("\r", "\n")
    md = (MarkdownIt("commonmark", {"breaks": breaks, "linkify": True, "html": True})
          .enable(["table", "strikethrough", "linkify"])
          .use(tasklists_plugin))
    return md.render(md_text)


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------
_IMG_TAG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_SRC_ATTR = re.compile(r'(\ssrc=")([^"]*)(")', re.IGNORECASE)
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


def image_size(path: Path) -> tuple[int, int] | None:
    """Return (width, height) of a PNG, GIF, or JPEG from its header, else None."""
    try:
        with open(path, "rb") as f:
            head = f.read(26)
            if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
                return struct.unpack(">II", head[16:24])
            if head[:6] in (b"GIF87a", b"GIF89a"):
                return struct.unpack("<HH", head[6:10])
            if head[:2] != b"\xff\xd8":
                return None
            f.seek(2)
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
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    data = f.read(5)
                    if len(data) < 5:
                        return None
                    h, w = struct.unpack(">HH", data[1:5])
                    return w, h
                f.seek(length - 2, 1)
    except OSError:
        return None


def _local_path(src: str, base_dir: Path) -> Path | None:
    """Return the local file an <img> src points at, or None for URLs."""
    raw = unquote(htmllib.unescape(src))
    if not raw or (_URL_SCHEME.match(raw) and not _DRIVE.match(raw)):
        return None
    path = Path(raw)
    return path if path.is_absolute() or _DRIVE.match(raw) else base_dir / path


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
        path = _local_path(sm.group(2), base_dir)
        if path is None:
            return tag
        if not path.is_file():
            warnings.append(f"WARNING: image not found: {htmllib.unescape(sm.group(2))}")
            return tag
        if mode == "embed":
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            new_src = f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")
        else:
            new_src = path.resolve().as_uri()
        tag = tag[:sm.start(2)] + htmllib.escape(new_src) + tag[sm.end(2):]
        if img_width > 0 and not re.search(r"\s(width|height)=", tag, re.IGNORECASE):
            size = image_size(path)
            if size and size[0] > img_width:
                w, h = size
                attrs = f' width="{img_width}" height="{round(h * img_width / w)}"'
                tag = re.sub(r"\s*/?>$", lambda e: attrs + e.group(0), tag, count=1)
        return tag

    return _IMG_TAG.sub(repl, html), warnings


def markdown_to_fragment(md_text: str, *, breaks: bool, base_dir: Path, image_mode: str,
                         img_width: int) -> tuple[str, list[str]]:
    """Convert Markdown to a styled HTML fragment. Returns (fragment, warnings)."""
    html = style_html(render_markdown(md_text, breaks))
    html, warnings = rewrite_images(html, base_dir, image_mode, img_width)
    return f'<div style="{FONT}">\n{html}</div>\n', warnings


def html_document(fragment: str) -> str:
    """Wrap a fragment in a complete UTF-8 HTML document."""
    return ('<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8">\n</head>\n<body>\n'
            f"{fragment}</body>\n</html>\n")


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------
def read_input(args: argparse.Namespace) -> tuple[str, Path]:
    """Return (markdown, base_dir) from the file, the clipboard, or stdin."""
    if args.file:
        path = Path(args.file)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise InputError(f"could not read {args.file}: {exc.strerror or exc}") from exc
        text, base = data.decode("utf-8-sig"), path.resolve().parent
    elif args.clip:
        raise InputError("not implemented")
    else:
        text, base = sys.stdin.buffer.read().decode("utf-8-sig"), Path.cwd()
    text = text.replace("\0", "")
    if not text.strip():
        raise InputError("the input is empty. Give some Markdown.")
    return text, base


# ---------------------------------------------------------------------------
def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="md2clip", description="Convert Markdown to styled HTML on the clipboard or in a file.")
    ap.add_argument("file", nargs="?", help="Markdown file (default: stdin)")
    ap.add_argument("-c", "--clip", action="store_true", help="read the Markdown from the clipboard")
    ap.add_argument("-o", "--output", help="write an HTML file instead of using the clipboard")
    ap.add_argument("--breaks", action="store_true", help="treat single line breaks as <br>")
    ap.add_argument("--img-width", type=int, default=720,
                    help="scale local images wider than this many pixels (0 = off, default 720)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the clipboard payload to stdout instead of writing the clipboard")
    args = ap.parse_args(argv)
    if args.file and args.clip:
        raise UsageError("give a FILE or --clip, not both")
    if args.dry_run and args.output:
        raise UsageError("--dry-run and --output cannot be combined")
    if args.img_width < 0:
        raise UsageError("--img-width must be 0 or more")
    return args


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:  # print on any console code page
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    try:
        args = parse_args(argv)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        md_text, base_dir = read_input(args)
    except InputError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.output:
        fragment, warnings = markdown_to_fragment(md_text, breaks=args.breaks, base_dir=base_dir,
                                                  image_mode="embed", img_width=args.img_width)
        data = html_document(fragment).encode("utf-8")
        try:
            Path(args.output).write_bytes(data)
        except OSError as exc:
            print(f"ERROR: could not write {args.output}: {exc.strerror or exc}", file=sys.stderr)
            return 1
        print(f"OK: wrote {len(md_text)} characters of Markdown as HTML to {args.output} "
              f"({len(data)} bytes).")
    else:
        print("ERROR: not implemented", file=sys.stderr)
        return 1

    for w in warnings:
        print(w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
