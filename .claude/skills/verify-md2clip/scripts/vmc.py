#!/usr/bin/env python3
"""
vmc.py - verification harness for the md2clip skill.

Run `setup` with the system Python. Run every other subcommand with the venv
Python that `setup` prints as PY=..., because they need the skill's packages.

    python  vmc.py setup                       # prints PY=... and RUN=...
    "$PY"   vmc.py doctor  --run "$RUN"
    "$PY"   vmc.py fixture --run "$RUN"         # fixtures into $RUN/work
    "$PY"   vmc.py run     --run "$RUN" --name o-basic -- "$PY" skills/md2clip/scripts/md2clip.py ...
    "$PY"   vmc.py check   --run "$RUN" --name nested-list --file "$RUN/evidence/basic.html"
    "$PY"   vmc.py cleanup --run "$RUN" [--venv]
"""

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT_DEFAULT = Path(tempfile.gettempdir()) / "verify-md2clip"
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
SKILL = REPO / "skills" / "md2clip"
SCRIPT = SKILL / "scripts" / "md2clip.py"
MDHTML = SKILL / "scripts" / "mdhtml.py"
MDHTML_COPY = REPO / "skills" / "work-summary" / "scripts" / "ws" / "mdhtml.py"
FIXTURES = HERE.parent / "fixtures"
EXTRA_DEPS = ["Pillow"]  # fixture images only; the skill itself never needs Pillow

NON_ASCII = "é — ✓ 😀 مرحبا"


def venv_python(root: Path) -> Path:
    sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return root / "venv" / sub


def posix(p: Path) -> str:
    return Path(p).resolve().as_posix()


def utf8_console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# --------------------------------------------------------------------------- setup

def cmd_setup(a):
    root = Path(a.root)
    root.mkdir(parents=True, exist_ok=True)
    py = venv_python(root)
    if not py.exists():
        print(f"[setup] creating venv in {root / 'venv'}", file=sys.stderr)
        subprocess.check_call([sys.executable, "-m", "venv", str(root / "venv")])
    print("[setup] ensuring deps from requirements.txt plus " + ", ".join(EXTRA_DEPS), file=sys.stderr)
    subprocess.check_call([str(py), "-m", "pip", "install", "-q", "--disable-pip-version-check",
                           "-r", str(SKILL / "requirements.txt"), *EXTRA_DEPS])
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
    run = root / "runs" / stamp
    (run / "work").mkdir(parents=True)
    (run / "evidence").mkdir(parents=True)
    print(f"PY={posix(py)}")
    print(f"RUN={posix(run)}")


# --------------------------------------------------------------------------- doctor

def cmd_doctor(a):
    ok = True

    def check(cond, msg):
        nonlocal ok
        print(("ok    " if cond else "FAIL  ") + msg)
        ok = ok and bool(cond)

    run = Path(a.run).resolve()
    check(run.is_dir() and (run / "evidence").is_dir(), f"run dir {posix(run)}")
    check(REPO not in run.parents, "run dir is outside the repo")
    check(SCRIPT.is_file(), f"script {posix(SCRIPT)}")
    same = MDHTML.is_file() and MDHTML_COPY.is_file() and MDHTML.read_bytes() == MDHTML_COPY.read_bytes()
    check(same, "shared mdhtml.py" if same else
          f"shared mdhtml.py copies differ: copy {posix(MDHTML)} over {posix(MDHTML_COPY)}")
    try:
        head = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "skills/md2clip"],
                               capture_output=True, text=True).stdout.strip()
        print(f"info  repo {posix(REPO)} @ {head or '?'}"
              + (" (skills/md2clip has uncommitted changes)" if dirty else ""))
    except FileNotFoundError:
        print("info  git not found; build revision unknown")
    print(f"info  python {sys.version.split()[0]} at {posix(Path(sys.executable))}, "
          f"utf8_mode={sys.flags.utf8_mode}, platform={sys.platform}")
    for mod in ("markdown_it", "mdit_py_plugins", "linkify_it", "PIL"):
        try:
            __import__(mod)
            check(True, f"import {mod}")
        except ImportError:
            check(False, f"import {mod} (run doctor with the PY from setup)")
    sys.exit(0 if ok else 1)


# --------------------------------------------------------------------------- fixture

def cmd_fixture(a):
    work = Path(a.run) / "work"
    work.mkdir(parents=True, exist_ok=True)
    for md in FIXTURES.glob("*.md"):
        # Byte copy, then force LF so the CRLF variant below is the only CRLF input.
        data = md.read_bytes().replace(b"\r\n", b"\n")
        (work / md.name).write_bytes(data)
    basic = (work / "basic.md").read_bytes()
    (work / "basic-crlf.md").write_bytes(basic.replace(b"\n", b"\r\n"))
    write_images(work)
    for p in sorted(work.rglob("*")):
        if p.is_file():
            print(posix(p))


def write_images(work: Path):
    from PIL import Image
    shots = work / "shots"
    shots.mkdir(exist_ok=True)
    specs = [("wide.png", (1600, 900), "PNG"), ("small.jpg", (300, 200), "JPEG"),
             ("anim.gif", (1000, 500), "GIF"), ("my shot é.png", (800, 400), "PNG")]
    for name, size, fmt in specs:
        Image.new("RGB", size, (25, 118, 210)).save(shots / name, fmt)
    # Stored 1600x900 with EXIF Orientation 6 (rotate 90): displayed 900x1600.
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (1600, 900), (25, 118, 210)).save(shots / "portrait.jpg", "JPEG", exif=exif)
    # Headers cut short: sizing must give up quietly, not crash.
    (shots / "trunc.gif").write_bytes(b"GIF89a\x01")
    (shots / "trunc.png").write_bytes((shots / "wide.png").read_bytes()[:20])
    wide = (shots / "wide.png").resolve()
    (work / "images-abs.md").write_text(f"![a](<{wide}>)\n\n![f]({wide.as_uri()})\n", encoding="utf-8")


# --------------------------------------------------------------------------- run

def cmd_run(a):
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        sys.exit("run: give the command after --")
    stdin = open(a.stdin, "rb") if a.stdin else subprocess.DEVNULL
    try:
        p = subprocess.run(cmd, cwd=REPO, stdin=stdin, capture_output=True)
    finally:
        if a.stdin:
            stdin.close()
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    ev = Path(a.run) / "evidence"
    ev.mkdir(parents=True, exist_ok=True)
    if a.stdout_file:
        Path(a.stdout_file).write_bytes(p.stdout)
    record = (f"$ {subprocess.list2cmdline(cmd)}\n"
              + (f"stdin: {a.stdin}\n" if a.stdin else "")
              + f"cwd: {posix(REPO)}\nexit: {p.returncode}\n"
              + "--- stdout ---\n" + (f"(saved to {a.stdout_file})\n" if a.stdout_file else out)
              + "--- stderr ---\n" + err)
    (ev / f"{a.name}.txt").write_text(record, encoding="utf-8", newline="\n")
    print(record)
    sys.exit(p.returncode)


# --------------------------------------------------------------------------- checks

def _tag_attrs(html: str, tag: str):
    return re.findall(r"<%s(\s[^>]*)?>" % tag, html)


def _wrapped_par(html: str) -> str:
    m = re.search(r"This paragraph is wrapped(.*?)across two lines", html, re.S)
    if not m:
        raise AssertionError("wrapped paragraph not found")
    return m.group(1)


def chk_nested_list(html, a):
    assert re.search(r"<li[^>]*>[^<]*<ul", html), "no <ul> nested inside an <li>"


def chk_table_style(html, a):
    tables = _tag_attrs(html, "table")
    assert tables, "no <table>"
    t = tables[0]
    assert 'border="1" cellspacing="0" cellpadding="6"' in t, f"table attrs missing: {t}"
    assert "border-collapse: collapse" in t, "no border-collapse"
    ths = _tag_attrs(html, "th")
    assert ths and all("background-color: #4472C4" in s for s in ths), "a <th> lacks the header color"
    centered = [s for s in ths if "text-align:center" in s]
    assert centered, "no centered <th> kept its alignment"
    tbody = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    assert tbody, "no <tbody>"
    rows = re.findall(r"<tr[\s>].*?</tr>", tbody.group(1), re.S)
    assert len(rows) == 3, f"expected 3 body rows, got {len(rows)}"
    striped = ["background-color: #DEEAF6" in r for r in rows]
    assert striped == [False, True, False], f"striping wrong: {striped}"


def chk_checkboxes(html, a):
    assert "☑ done" in html, "no ☑ done"
    assert "☐ todo" in html, "no ☐ todo"
    assert "<input" not in html, "an <input> survived"


def chk_extras(html, a):
    for needle in ("<s>struck</s>", '<a href="https://example.com"', '<span style="color:red">raw</span>',
                   NON_ASCII, "Calibri", "Edit SKILL.md and setup.py before"):
        assert needle in html, f"missing {needle!r}"
    for name in ("SKILL.md", "setup.py"):
        assert f'href="http://{name}"' not in html, f"file name {name} became a web link"


def chk_no_breaks(html, a):
    assert "<br" not in _wrapped_par(html), "wrapped paragraph has a <br>"


def chk_breaks(html, a):
    assert "<br" in _wrapped_par(html), "wrapped paragraph has no <br>"


def chk_no_cr(html, a):
    assert "\r" not in html, "a carriage return is in the output"

def _img(html, needle):
    tags = [t for t in re.findall(r"<img\b[^>]*>", html) if needle in t]
    assert tags, f"no <img> containing {needle!r}"
    return tags

def _attr(tag, name):
    m = re.search(r'\s%s="([^"]*)"' % name, tag)
    return m.group(1) if m else None

def chk_img_link(html, a):
    wide = [t for t in _img(html, "wide.png") if _attr(t, "alt") == "w"][0]
    gif = _img(html, "anim.gif")[0]
    small = _img(html, "small.jpg")[0]
    for tag, h in ((wide, "405"), (gif, "360")):
        assert _attr(tag, "src").startswith("file:///"), f"not a file:/// src: {tag}"
        assert _attr(tag, "width") == "720" and _attr(tag, "height") == h, f"size wrong: {tag}"
    assert _attr(small, "src").startswith("file:///") and _attr(small, "width") is None, f"small wrong: {small}"
    shots = [t for t in re.findall(r"<img\b[^>]*>", html) if _attr(t, "alt") in ("sp", "enc")]
    assert len(shots) == 2, f"expected 2 'my shot' images, got {len(shots)}"
    srcs = {_attr(t, "src") for t in shots}
    assert len(srcs) == 1 and "my%20shot%20%C3%A9.png" in next(iter(srcs)), f"'my shot' srcs: {srcs}"
    assert _attr(shots[0], "src").startswith("file:///"), "'my shot' not file:///"
    assert _attr(_img(html, "example.com")[0], "src") == "https://example.com/x.png", "remote src changed"
    assert _attr(_img(html, "missing.png")[0], "src") == "shots/missing.png", "missing src changed"
    raw = [t for t in re.findall(r"<img\b[^>]*>", html) if _attr(t, "width") == "100"]
    assert raw and _attr(raw[0], "height") is None, f"raw <img> width changed or height added: {raw}"
    assert _attr(raw[0], "src").startswith("file:///"), "raw <img> src not rewritten"

def chk_img_embed(html, a):
    srcs = [_attr(t, "src") for t in re.findall(r"<img\b[^>]*>", html)]
    for prefix in ("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/gif;base64,"):
        assert any(s.startswith(prefix) for s in srcs), f"no src starting {prefix}"
    assert not any(s.startswith("file:") for s in srcs), "a file: src in embed mode"

def chk_img_warn(text, a):
    exit_line = re.search(r"^exit: (\d+)\s*$", text, re.M)
    assert exit_line and exit_line.group(1) == "0", "exit code is not 0"
    err = text.split("--- stderr ---", 1)[1]
    warns = [w.strip() for w in re.findall(r"WARNING: image not found: (.*)", err)]
    assert warns == ["shots/missing.png", "shots/missing one.png"], f"warnings: {warns}"


def _by_alt(html, alt):
    tags = [t for t in re.findall(r"<img\b[^>]*>", html)
            if re.search(r"""\salt=(?:"%s"|'%s'|%s[\s>/])""" % ((re.escape(alt),) * 3), t)]
    assert tags, f"no <img> with alt {alt!r}"
    return tags[0]


def _src(tag):
    m = re.search(r"""\ssrc=(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", tag)
    return next(g for g in m.groups() if g is not None) if m else None


def chk_img_extra(html, a):
    """Review fixes: odd headers, quoting, alt text, EXIF rotation, raw HTML attributes."""
    for alt in ("t", "tp"):
        tag = _by_alt(html, alt)
        assert _src(tag).startswith("file:///") and _attr(tag, "width") is None, f"truncated: {tag}"
    for alt in ("sq", "uq"):
        assert _src(_by_alt(html, alt)).startswith("file:///"), f"{alt} src not rewritten"
    tag = _by_alt(html, "set width=5")
    assert _attr(tag, "width") == "720" and _attr(tag, "height") == "405", f"alt text blocked the cap: {tag}"
    tag = _by_alt(html, "p")
    assert _attr(tag, "width") == "720" and _attr(tag, "height") == "1280", f"EXIF rotation ignored: {tag}"
    assert re.search(r'<a title="x>y" href="http://e.test" style="[^"]*#0563C1', html), "raw <a> attributes broken"
    tables = re.findall(r"<table\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*>", html)
    raw = [t for t in tables if "width:50%" in t]
    assert raw and raw[0].count("style=") == 1 and "border-collapse" in raw[0], f"table style not merged: {raw}"


def chk_img_file_url(html, a):
    srcs = [_src(t) for t in re.findall(r"<img\b[^>]*>", html)]
    assert len(srcs) == 2 and all(s.startswith("data:image/png;base64,") for s in srcs), f"srcs: {srcs}"

def chk_img_unreadable(_, a):
    """An image that exists but cannot be read gives a warning in embed mode, not a crash."""
    sys.dont_write_bytecode = True  # keep __pycache__ out of the repo
    sys.path.insert(0, str(SCRIPT.parent))
    import md2clip

    work = Path(a.run) / "work"
    real = Path.read_bytes

    def locked(self):
        if self.name == "wide.png":
            raise PermissionError(13, "Permission denied")
        return real(self)

    Path.read_bytes = locked
    try:
        html, warnings = md2clip.rewrite_images(
            '<img src="shots/wide.png" alt="w"><img src="shots/small.jpg" alt="s">', work, "embed", 720)
    finally:
        Path.read_bytes = real
    assert warnings == ["WARNING: image not readable: shots/wide.png (Permission denied)"], f"warnings: {warnings}"
    assert '<img src="shots/wide.png" alt="w">' in html, f"unreadable src changed: {html}"
    assert 'src="data:image/jpeg;base64,' in html, f"readable image not embedded: {html}"


def chk_no_width(html, a):
    widths = [_attr(t, "width") for t in re.findall(r"<img\b[^>]*>", html)]
    assert [w for w in widths if w] == ["100"], f"widths: {widths}"

def _cf_offsets(data: bytes) -> dict:
    head = data[:400].decode("ascii", "replace")
    offs = {}
    for key in ("StartHTML", "EndHTML", "StartFragment", "EndFragment"):
        m = re.search(r"^%s:(\d+)\r?$" % key, head, re.M)
        assert m, f"CF_HTML header has no {key}"
        offs[key] = int(m.group(1))
    return offs


def cf_fragment(data: bytes) -> bytes:
    o = _cf_offsets(data)
    return data[o["StartFragment"]:o["EndFragment"]]


def chk_cf_html(_, a):
    data = Path(a.file).read_bytes().rstrip(b"\0")
    assert data.startswith(b"Version:"), "not a CF_HTML payload"
    o = _cf_offsets(data)
    assert data[o["StartHTML"]:o["StartHTML"] + 6] == b"<html>", "StartHTML is not on <html>"
    start = b"<!--StartFragment-->"
    assert data[o["StartFragment"] - len(start):o["StartFragment"]] == start, "StartFragment is off"
    assert data[o["EndFragment"]:].startswith(b"<!--EndFragment-->"), "EndFragment is off"
    assert o["EndHTML"] == len(data) and data.endswith(b"</html>"), "EndHTML is not the end"
    frag = data[o["StartFragment"]:o["EndFragment"]].decode("utf-8")
    if a.text:
        assert a.text in frag, f"fragment lacks {a.text!r}"


def chk_backends(_, a):
    """macOS and Linux backends, with subprocess.run and shutil.which replaced by recorders."""
    import types
    sys.dont_write_bytecode = True  # keep __pycache__ out of the repo
    sys.path.insert(0, str(SCRIPT.parent))
    import md2clip

    calls = []

    def fake_run(cmd, **kw):  # md2clip always runs tools in bytes mode
        calls.append((list(cmd), kw))
        return types.SimpleNamespace(returncode=0, stdout=b"clip text", stderr=b"")

    tools = set()
    md2clip.subprocess.run = fake_run
    md2clip.shutil.which = lambda name: f"/usr/bin/{name}" if name in tools else None

    def unhex(script, cls):
        m = re.search(r"«data %s([0-9A-F]+)»" % cls, script)
        assert m, f"no «data {cls}...» in the osascript script"
        return bytes.fromhex(m.group(1)).decode("utf-8")

    # macOS write: script through stdin, both formats, hex round trip, 2 MB still on stdin.
    text = "# é ✓ \"q\""
    for html in ("<p>é ✓ \"q\" مرحبا</p>", "x" * 2_000_000):
        calls.clear()
        md2clip._mac_write(html, text)
        cmd, kw = calls[0]
        assert cmd == ["osascript", "-"], f"osascript argv: {cmd}"
        script = kw["input"].decode("utf-8")
        assert unhex(script, "HTML") == html and unhex(script, "utf8") == text, "hex does not round-trip"
    calls.clear()
    assert md2clip._mac_read_text() == "clip text" and calls[0][0] == ["pbpaste"], f"mac read: {calls}"

    # Linux: Wayland, then X11, then no tool.
    os.environ["WAYLAND_DISPLAY"] = "wayland-0"
    tools.update({"wl-copy", "xclip"})
    calls.clear()
    md2clip._linux_write("<p>x</p>")
    cmd, kw = calls[0]
    assert cmd == ["wl-copy", "--type", "text/html"], f"wayland write: {cmd}"
    calls.clear()
    md2clip._linux_read_text()
    assert calls[0][0] == ["wl-paste", "--no-newline"], f"wayland read: {calls[0][0]}"

    del os.environ["WAYLAND_DISPLAY"]
    calls.clear()
    md2clip._linux_write("<p>x</p>")
    cmd, kw = calls[0]
    assert cmd == ["xclip", "-selection", "clipboard", "-t", "text/html"], f"x11 write: {cmd}"
    assert kw.get("stdout") == subprocess.DEVNULL and kw.get("stderr") == subprocess.DEVNULL, \
        "xclip output must not be captured (it keeps running)"
    calls.clear()
    md2clip._linux_read_text()
    assert calls[0][0] == ["xclip", "-selection", "clipboard", "-o"], f"x11 read: {calls[0][0]}"

    tools.clear()
    try:
        md2clip._linux_write("<p>x</p>")
        raise AssertionError("no error without a clipboard tool")
    except md2clip.ClipboardError as exc:
        assert "wl-clipboard" in str(exc) and "xclip" in str(exc), f"message: {exc}"


CHECKS = {
    "img-extra": chk_img_extra,
    "img-file-url": chk_img_file_url,
    "img-unreadable": chk_img_unreadable,
    "backends": chk_backends,
    "cf-html": chk_cf_html,
    "img-link": chk_img_link,
    "img-embed": chk_img_embed,
    "img-warn": chk_img_warn,
    "no-width": chk_no_width,
    "nested-list": chk_nested_list,
    "table-style": chk_table_style,
    "checkboxes": chk_checkboxes,
    "extras": chk_extras,
    "no-breaks": chk_no_breaks,
    "breaks": chk_breaks,
    "no-cr": chk_no_cr,
}

def cmd_check(a):
    fn = CHECKS[a.name]
    try:
        text = None
        if a.file:
            data = Path(a.file).read_bytes().rstrip(b"\0")
            # Checks on a CF_HTML payload look at the fragment only (the header uses CRLF).
            if data.startswith(b"Version:") and fn is not chk_cf_html:
                data = cf_fragment(data)
            text = data.decode("utf-8")
        fn(text, a)
    except AssertionError as exc:
        print(f"FAIL {a.name}: {exc}")
        sys.exit(1)
    print(f"PASS {a.name}")

# --------------------------------------------------------------------------- Windows clipboard
# The harness has its own ctypes reader and writer, so it never trusts md2clip's code
# to prove what md2clip put on the clipboard.

def _win():
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    u.OpenClipboard.argtypes, u.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    u.CloseClipboard.restype = wintypes.BOOL
    u.EmptyClipboard.restype = wintypes.BOOL
    u.RegisterClipboardFormatW.argtypes, u.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], wintypes.UINT
    u.GetClipboardData.argtypes, u.GetClipboardData.restype = [wintypes.UINT], ctypes.c_void_p
    u.SetClipboardData.argtypes, u.SetClipboardData.restype = [wintypes.UINT, ctypes.c_void_p], ctypes.c_void_p
    k.GlobalAlloc.argtypes, k.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], ctypes.c_void_p
    k.GlobalLock.argtypes, k.GlobalLock.restype = [ctypes.c_void_p], ctypes.c_void_p
    k.GlobalUnlock.argtypes, k.GlobalUnlock.restype = [ctypes.c_void_p], wintypes.BOOL
    k.GlobalSize.argtypes, k.GlobalSize.restype = [ctypes.c_void_p], ctypes.c_size_t
    return ctypes, u, k


def _win_open(u):
    import time
    for _ in range(20):
        if u.OpenClipboard(None):
            return
        time.sleep(0.1)
    sys.exit("could not open the clipboard")


def win_get(fmt_name: str | None) -> bytes | None:
    ctypes, u, k = _win()
    fmt = 13 if fmt_name is None else u.RegisterClipboardFormatW(fmt_name)
    _win_open(u)
    try:
        h = u.GetClipboardData(fmt)
        if not h:
            return None
        p = k.GlobalLock(h)
        try:
            return ctypes.string_at(p, k.GlobalSize(h))
        finally:
            k.GlobalUnlock(h)
    finally:
        u.CloseClipboard()


def win_get_text() -> str | None:
    raw = win_get(None)
    if raw is None:
        return None
    text = raw.decode("utf-16-le", "replace")
    return text.split("\0", 1)[0]


def win_set_text(text: str):
    ctypes, u, k = _win()
    data = text.encode("utf-16-le") + b"\0\0"
    h = k.GlobalAlloc(0x0002, len(data))
    if not h:
        sys.exit("GlobalAlloc failed")
    p = k.GlobalLock(h)
    if not p:
        sys.exit("GlobalLock failed")
    ctypes.memmove(p, data, len(data))
    k.GlobalUnlock(h)
    _win_open(u)
    try:
        if not u.EmptyClipboard():
            sys.exit("EmptyClipboard failed")
        if not u.SetClipboardData(13, h):
            sys.exit("SetClipboardData failed")
    finally:
        u.CloseClipboard()


def cmd_clip_save(a):
    text = win_get_text()
    path = Path(a.run) / "work" / "clip-saved.txt"
    path.write_text("" if text is None else text, encoding="utf-8", newline="")
    print(f"saved {0 if text is None else len(text)} characters of clipboard text")


def cmd_clip_restore(a):
    path = Path(a.run) / "work" / "clip-saved.txt"
    if not path.exists():
        sys.exit("clip-restore: nothing saved for this run (run clip-save first)")
    win_set_text(path.read_text(encoding="utf-8", newline=""))
    path.unlink()  # restored; cleanup checks for this file
    print("restored the saved clipboard text")


def cmd_clip_dump(a):
    ev = Path(a.run) / "evidence"
    html = win_get("HTML Format")
    text = win_get_text()
    (ev / f"{a.name}.cfhtml").write_bytes(html or b"")
    (ev / f"{a.name}.txt").write_text(text or "", encoding="utf-8", newline="")
    print("HTML Format: " + (f"{len(html)} bytes" if html else "absent") + "; text: "
          + (f"{len(text)} characters" if text is not None else "absent"))


def cmd_clip_set_text(a):
    text = Path(a.text_file).read_bytes().decode("utf-8")
    if a.nul:
        text += "\0"
    win_set_text(text)
    print(f"clipboard text set ({len(text)} characters)")


# --------------------------------------------------------------------------- cleanup

def cmd_cleanup(a):
    run = Path(a.run).resolve()
    root = Path(a.root).resolve()
    if root not in run.parents:
        sys.exit(f"cleanup: refusing {posix(run)}, it is not under {posix(root)}")
    if (run / "work" / "clip-saved.txt").exists():
        sys.exit("cleanup: the user's clipboard text is saved but not restored; run clip-restore first")
    shutil.rmtree(run / "work", ignore_errors=True)
    print(f"deleted {posix(run / 'work')}; evidence kept in {posix(run / 'evidence')}")
    if a.venv:
        shutil.rmtree(root / "venv", ignore_errors=True)
        print(f"deleted {posix(root / 'venv')}")


# --------------------------------------------------------------------------- main

def main():
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT_DEFAULT), help="where the venv and runs live")
    sub = ap.add_subparsers(dest="cmd_name", required=True)

    sub.add_parser("setup").set_defaults(func=cmd_setup)

    p = sub.add_parser("doctor")
    p.add_argument("--run", required=True)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("fixture")
    p.add_argument("--run", required=True)
    p.set_defaults(func=cmd_fixture)

    p = sub.add_parser("run", help="run a command from the repo root and save its output as evidence")
    p.add_argument("--run", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--stdin", help="file fed to the command's stdin (default: empty)")
    p.add_argument("--stdout-file", help="save the raw stdout bytes to this file")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("check")
    p.add_argument("--run", required=True)
    p.add_argument("--name", required=True, choices=sorted(CHECKS))
    p.add_argument("--file")
    p.add_argument("--text", help="cf-html: text the fragment must contain")
    p.set_defaults(func=cmd_check)

    for name, func in (("clip-save", cmd_clip_save), ("clip-restore", cmd_clip_restore)):
        p = sub.add_parser(name, help="Windows: save or restore the user's clipboard text")
        p.add_argument("--run", required=True)
        p.set_defaults(func=func)

    p = sub.add_parser("clip-dump", help="Windows: save the clipboard's HTML Format and text as evidence")
    p.add_argument("--run", required=True)
    p.add_argument("--name", required=True)
    p.set_defaults(func=cmd_clip_dump)

    p = sub.add_parser("clip-set-text", help="Windows: put a file's text on the clipboard")
    p.add_argument("--run", required=True)
    p.add_argument("--text-file", required=True)
    p.add_argument("--nul", action="store_true", help="append a NUL character")
    p.set_defaults(func=cmd_clip_set_text)

    p = sub.add_parser("cleanup")
    p.add_argument("--run", required=True)
    p.add_argument("--venv", action="store_true")
    p.set_defaults(func=cmd_cleanup)

    a = ap.parse_args()
    a.func(a)

if __name__ == "__main__":
    main()
