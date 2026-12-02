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
    wide = (shots / "wide.png").resolve()
    (work / "images-abs.md").write_text(f"![a](<{wide}>)\n", encoding="utf-8")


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

def _read(path) -> str:
    return Path(path).read_bytes().decode("utf-8")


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
                   NON_ASCII, "Calibri"):
        assert needle in html, f"missing {needle!r}"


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
    assert warns == ["shots/missing.png"], f"warnings: {warns}"

def chk_no_width(html, a):
    widths = [_attr(t, "width") for t in re.findall(r"<img\b[^>]*>", html)]
    assert [w for w in widths if w] == ["100"], f"widths: {widths}"

CHECKS = {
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
        fn(_read(a.file) if a.file else None, a)
    except AssertionError as exc:
        print(f"FAIL {a.name}: {exc}")
        sys.exit(1)
    print(f"PASS {a.name}")

# --------------------------------------------------------------------------- cleanup

def cmd_cleanup(a):
    run = Path(a.run).resolve()
    root = Path(a.root).resolve()
    if root not in run.parents:
        sys.exit(f"cleanup: refusing {posix(run)}, it is not under {posix(root)}")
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
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("cleanup")
    p.add_argument("--run", required=True)
    p.add_argument("--venv", action="store_true")
    p.set_defaults(func=cmd_cleanup)

    a = ap.parse_args()
    a.func(a)

if __name__ == "__main__":
    main()
