#!/usr/bin/env python3
"""
vws.py - verification harness for the work-summary skill.

Run `setup` with the system Python. Run the tests with the venv Python it prints as PY=...,
because they need the skill's packages.

    python  vws.py setup                      # prints PY=... and ROOT=...
    "$PY" -m pytest .claude/skills/verify-work-summary/tests/<file> -q
    python  vws.py cleanup [--venv]
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT_DEFAULT = Path(tempfile.gettempdir()) / "verify-work-summary"
HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
SKILL = REPO / "skills" / "work-summary"
EXTRA_DEPS = ["pytest"]  # the harness only; the skill itself never needs it


def venv_python(root: Path) -> Path:
    sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return root / "venv" / sub


def posix(p: Path) -> str:
    return Path(p).absolute().as_posix()  # not resolve(): a symlinked or subst folder keeps the path it was given


def utf8_console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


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
    print(f"PY={posix(py)}")
    print(f"ROOT={posix(root)}")


def cmd_cleanup(a):
    root = Path(a.root).resolve()
    if a.venv:
        shutil.rmtree(root / "venv", ignore_errors=True)
        print(f"deleted {posix(root / 'venv')}")
    else:
        for sub in root.glob("runs") if root.exists() else []:
            shutil.rmtree(sub, ignore_errors=True)
            print(f"deleted {posix(sub)}")
        print("kept the venv (pass --venv to delete it too)")


def main():
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT_DEFAULT), help="where the venv lives")
    sub = ap.add_subparsers(dest="cmd_name", required=True)
    sub.add_parser("setup").set_defaults(func=cmd_setup)
    p = sub.add_parser("cleanup")
    p.add_argument("--venv", action="store_true")
    p.set_defaults(func=cmd_cleanup)
    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
