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
import os
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from mdhtml import html_document, markdown_to_fragment, rewrite_images  # noqa: F401  (vmc uses md2clip.rewrite_images)
except ImportError as _exc:
    if _exc.name == "mdhtml":
        print(f"ERROR: mdhtml.py is missing: it must sit next to {Path(__file__).name} "
              f"in {Path(__file__).resolve().parent}", file=sys.stderr)
        sys.exit(1)
    _PACKAGES = {"markdown_it": "markdown-it-py", "mdit_py_plugins": "mdit-py-plugins",
                 "linkify_it": "linkify-it-py"}
    _name = _PACKAGES.get((_exc.name or "").split(".")[0], _exc.name)
    print(f"ERROR: {_name} is not installed. Run: python -m pip install -r "
          f"{Path(__file__).resolve().parent.parent / 'requirements.txt'}", file=sys.stderr)
    sys.exit(1)


class UsageError(Exception):
    """Bad command-line combination (exit 2)."""


class InputError(Exception):
    """Missing or empty input (exit 1)."""


# ---------------------------------------------------------------------------
# CF_HTML envelope (Windows "HTML Format")
# ---------------------------------------------------------------------------
OFFSET_DIGITS = 10  # fixed width => header length is constant regardless of values
HEADER_TEMPLATE = (
    "Version:0.9\r\n"
    "StartHTML:{start_html:0%dd}\r\n"
    "EndHTML:{end_html:0%dd}\r\n"
    "StartFragment:{start_frag:0%dd}\r\n"
    "EndFragment:{end_frag:0%dd}\r\n"
) % ((OFFSET_DIGITS,) * 4)

HTML_PREFIX = (
    "<html>\r\n<head>\r\n"
    '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">\r\n'
    "</head>\r\n<body>\r\n"
    "<!--StartFragment-->"
)
HTML_SUFFIX = "<!--EndFragment-->\r\n</body>\r\n</html>"


def build_cf_html(fragment: str) -> bytes:
    """Build a CF_HTML payload. All offsets are byte positions in the UTF-8 data.

    Offsets are computed from the actual encoded bytes of each part:
      StartHTML     -> first byte of "<html>"
      StartFragment -> first byte after "<!--StartFragment-->"
      EndFragment   -> first byte of "<!--EndFragment-->"
      EndHTML       -> byte just after "</html>"
    """
    header_len = len(HEADER_TEMPLATE.format(start_html=0, end_html=0,
                                            start_frag=0, end_frag=0).encode("utf-8"))
    prefix_b = HTML_PREFIX.encode("utf-8")
    frag_b = fragment.encode("utf-8")
    suffix_b = HTML_SUFFIX.encode("utf-8")

    start_html = header_len
    start_frag = start_html + len(prefix_b)
    end_frag = start_frag + len(frag_b)
    end_html = end_frag + len(suffix_b)

    header_b = HEADER_TEMPLATE.format(start_html=start_html, end_html=end_html,
                                      start_frag=start_frag, end_frag=end_frag).encode("utf-8")
    if len(header_b) != header_len:  # only possible if a value exceeds OFFSET_DIGITS
        raise ValueError("CF_HTML content too large for header offset width")

    payload = header_b + prefix_b + frag_b + suffix_b
    # Sanity checks against the real bytes.
    assert payload[start_html:start_html + 6] == b"<html>"
    assert payload[start_frag - len(b"<!--StartFragment-->"):start_frag] == b"<!--StartFragment-->"
    assert payload[end_frag:end_frag + len(b"<!--EndFragment-->")] == b"<!--EndFragment-->"
    assert payload[:end_html].endswith(b"</html>") and len(payload) == end_html
    return payload


def clipboard_payload(fragment: str, platform: str) -> bytes:
    """The bytes the HTML clipboard format gets on `platform` (CF_HTML on Windows)."""
    if platform == "win32":
        return build_cf_html(fragment)
    return html_document(fragment).encode("utf-8")


# ---------------------------------------------------------------------------
# Clipboard
# ---------------------------------------------------------------------------
class ClipboardError(Exception):
    """The clipboard could not be read or written (exit 1)."""


CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def _win_api():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    sigs = [
        (user32.OpenClipboard, [wintypes.HWND], wintypes.BOOL),
        (user32.CloseClipboard, [], wintypes.BOOL),
        (user32.EmptyClipboard, [], wintypes.BOOL),
        (user32.IsClipboardFormatAvailable, [wintypes.UINT], wintypes.BOOL),
        (user32.RegisterClipboardFormatW, [wintypes.LPCWSTR], wintypes.UINT),
        (user32.GetClipboardData, [wintypes.UINT], ctypes.c_void_p),
        (user32.SetClipboardData, [wintypes.UINT, ctypes.c_void_p], ctypes.c_void_p),
        (kernel32.GlobalAlloc, [wintypes.UINT, ctypes.c_size_t], ctypes.c_void_p),
        (kernel32.GlobalFree, [ctypes.c_void_p], ctypes.c_void_p),
        (kernel32.GlobalLock, [ctypes.c_void_p], ctypes.c_void_p),
        (kernel32.GlobalUnlock, [ctypes.c_void_p], wintypes.BOOL),
        (kernel32.GlobalSize, [ctypes.c_void_p], ctypes.c_size_t),
        (user32.CreateWindowExW, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID],
         wintypes.HWND),
        (user32.DestroyWindow, [wintypes.HWND], wintypes.BOOL),
    ]
    for fn, argtypes, restype in sigs:
        fn.argtypes, fn.restype = argtypes, restype
    return ctypes, user32, kernel32


def _win_open(user32, owner=None, retries: int = 10, delay: float = 0.1) -> None:
    """Open the clipboard, retrying while another app holds it."""
    import time

    for attempt in range(retries):
        if user32.OpenClipboard(owner):
            return
        if attempt < retries - 1:
            time.sleep(delay)
    raise ClipboardError("the clipboard is busy (another app is holding it). Try again.")


def _win_read_text() -> str | None:
    ctypes, user32, kernel32 = _win_api()
    _win_open(user32)
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _win_write(cf_html: bytes, plain_text: str) -> None:
    ctypes, user32, kernel32 = _win_api()
    html_format = user32.RegisterClipboardFormatW("HTML Format")
    if not html_format:
        raise ClipboardError("could not register the HTML clipboard format")
    # Windows plain text uses CRLF line endings.
    crlf = plain_text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    items = [(html_format, cf_html + b"\0"), (CF_UNICODETEXT, crlf.encode("utf-16-le") + b"\0\0")]

    # Fill both memory blocks before touching the clipboard, so a memory failure
    # leaves the user's clipboard as it was.
    handles = []
    try:
        for fmt, data in items:
            handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not handle:
                raise ClipboardError("out of memory for the clipboard data")
            handles.append((fmt, handle))
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                raise ClipboardError("could not lock the clipboard memory")
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(handle)
    except ClipboardError:
        for _, handle in handles:
            kernel32.GlobalFree(handle)
        raise

    # A hidden message-only window owns the clipboard data: with a NULL owner,
    # Windows documents that SetClipboardData may fail after EmptyClipboard.
    HWND_MESSAGE = ctypes.c_void_p(-3)
    owner = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, HWND_MESSAGE, None, None, None)
    try:
        _win_open(user32, owner)
    except ClipboardError:
        for _, handle in handles:
            kernel32.GlobalFree(handle)
        if owner:
            user32.DestroyWindow(owner)
        raise
    try:
        if not user32.EmptyClipboard():
            for _, handle in handles:
                kernel32.GlobalFree(handle)
            raise ClipboardError("could not empty the clipboard")
        for i, (fmt, handle) in enumerate(handles):
            if not user32.SetClipboardData(fmt, handle):
                for _, left in handles[i:]:  # the clipboard did not take ownership of these
                    kernel32.GlobalFree(left)
                partial = " (the HTML is on it, the plain text is not)" if i else ""
                raise ClipboardError("could not put the data on the clipboard" + partial)
    finally:
        user32.CloseClipboard()
        # The data outlives the owner window: both formats hold real memory, not
        # delayed rendering, so destroying the window leaves the clipboard intact.
        if owner:
            user32.DestroyWindow(owner)


def _run_tool(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, **kw)
    except OSError as exc:
        raise ClipboardError(f"could not run {cmd[0]}: {exc.strerror or exc}") from exc


def _tool_failed(cmd: list[str], proc) -> ClipboardError:
    err = (proc.stderr or b"").decode("utf-8", "replace").strip()
    return ClipboardError(f"{cmd[0]} failed (exit {proc.returncode})" + (f": {err}" if err else ""))


def _mac_write(html_doc: str, plain_text: str) -> None:
    # Hex data literals need no escaping, and the script goes through stdin so a
    # large payload never hits the argument-length limit.
    script = ("set the clipboard to {«class HTML»:«data HTML"
              + html_doc.encode("utf-8").hex().upper()
              + "», «class utf8»:«data utf8"
              + plain_text.encode("utf-8").hex().upper()
              + "»}\n")
    cmd = ["osascript", "-"]
    proc = _run_tool(cmd, input=script.encode("utf-8"), capture_output=True)
    if proc.returncode != 0:
        raise _tool_failed(cmd, proc)


def _mac_read_text() -> str | None:
    cmd = ["pbpaste"]
    proc = _run_tool(cmd, capture_output=True, env={**os.environ, "LANG": "en_US.UTF-8"})
    if proc.returncode != 0:
        raise _tool_failed(cmd, proc)
    return proc.stdout.decode("utf-8", "replace")


def _linux_tool() -> str:
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return "wl"
    if shutil.which("xclip"):
        return "xclip"
    raise ClipboardError("no clipboard tool found: install wl-clipboard (Wayland) or xclip (X11)")


def _linux_write(html_doc: str) -> None:
    if _linux_tool() == "wl":
        cmd = ["wl-copy", "--type", "text/html"]
    else:
        cmd = ["xclip", "-selection", "clipboard", "-t", "text/html"]
    # The tool keeps running in the background to serve the clipboard, so its
    # output is not captured (a captured pipe would block until it exits).
    proc = _run_tool(cmd, input=html_doc.encode("utf-8"),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if proc.returncode != 0:
        raise ClipboardError(f"{cmd[0]} failed (exit {proc.returncode})")


def _linux_read_text() -> str | None:
    if _linux_tool() == "wl":
        cmd = ["wl-paste", "--no-newline"]
    else:
        cmd = ["xclip", "-selection", "clipboard", "-o"]
    proc = _run_tool(cmd, capture_output=True)
    if proc.returncode != 0:
        return None  # both tools exit non-zero when the clipboard holds no text
    return proc.stdout.decode("utf-8", "replace")


def read_clipboard_text() -> str | None:
    """Return the clipboard's text, or None when it holds no text."""
    if sys.platform == "win32":
        return _win_read_text()
    if sys.platform == "darwin":
        return _mac_read_text()
    return _linux_read_text()


def write_clipboard(fragment: str, plain_text: str) -> int:
    """Put the HTML fragment (and the Markdown as plain text) on the clipboard.

    Linux gets the HTML only: wl-copy and xclip set one type per call.
    Returns the size in bytes of the HTML payload.
    """
    payload = clipboard_payload(fragment, sys.platform)
    if sys.platform == "win32":
        _win_write(payload, plain_text)
    elif sys.platform == "darwin":
        _mac_write(payload.decode("utf-8"), plain_text)
    else:
        _linux_write(payload.decode("utf-8"))
    return len(payload)


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------
def _decode(data: bytes, source: str) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputError(f"{source} is not valid UTF-8 (byte {exc.start}).") from exc


def read_input(args: argparse.Namespace) -> tuple[str, Path]:
    """Return (markdown, base_dir) from the file, the clipboard, or stdin."""
    if args.file and args.file != "-":
        path = Path(args.file)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise InputError(f"could not read {args.file}: {exc.strerror or exc}") from exc
        text, base = _decode(data, args.file), path.resolve().parent
    elif args.clip:
        text = read_clipboard_text()
        if text is None or not text.replace("\0", "").strip():
            raise InputError("the clipboard has no text. Copy some Markdown first.")
        base = Path.cwd()
    else:
        text, base = _decode(sys.stdin.buffer.read(), "stdin"), Path.cwd()
    text = text.replace("\0", "")
    if not text.strip():
        raise InputError("the input is empty. Give some Markdown.")
    return text, base


# ---------------------------------------------------------------------------
def _same_path(a: str, b: str) -> bool:
    """True when two paths name the same file (case-insensitively on Windows)."""
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="md2clip", description="Convert Markdown to styled HTML on the clipboard or in a file.")
    ap.add_argument("file", nargs="?", help="Markdown file (default, or -: stdin)")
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
    if args.output and args.file and args.file != "-" and _same_path(args.file, args.output):
        raise UsageError("--output is the input file; give a different path")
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
    except (InputError, ClipboardError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    # The whole payload is built before the clipboard is opened, so a failed
    # conversion leaves the clipboard as it was.
    fragment, warnings = markdown_to_fragment(
        md_text, breaks=args.breaks, base_dir=base_dir,
        image_mode="embed" if args.output else "link", img_width=args.img_width)

    if args.output:
        data = html_document(fragment).encode("utf-8")
        try:
            Path(args.output).write_bytes(data)
        except OSError as exc:
            print(f"ERROR: could not write {args.output}: {exc.strerror or exc}", file=sys.stderr)
            return 1
        print(f"OK: wrote {len(md_text)} characters of Markdown as HTML to {args.output} "
              f"({len(data)} bytes).")
    elif args.dry_run:
        sys.stdout.flush()
        sys.stdout.buffer.write(clipboard_payload(fragment, sys.platform))
        sys.stdout.buffer.flush()
    else:
        try:
            size = write_clipboard(fragment, md_text)
        except ClipboardError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"OK: copied {len(md_text)} characters of Markdown to the clipboard as HTML "
              f"({size} bytes).")

    for w in warnings:
        print(w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
