#!/usr/bin/env python3
"""
auth.py - keep the secrets the readers need: Bitbucket API tokens (and, later, Graph sign-ins).

    auth.py bitbucket set-token WORKSPACE      read the token from stdin (a prompt on a terminal)
    auth.py bitbucket remove-token WORKSPACE
    auth.py status                             one line per configured Bitbucket workspace

Tokens live in the OS keychain (service work-summary, name bitbucket:<workspace>). A token is never
taken as an argument and never printed. status reads the config, so it needs one (config.py init).
Exit: 0 success, 1 runtime error, 2 usage error.
"""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.cli import ArgParser, UsageError, run_main  # noqa: E402
from ws.keychain import delete_secret, get_secret, set_secret  # noqa: E402
from ws.sources.bitbucket import secret_name  # noqa: E402


def build_parser() -> ArgParser:
    ap = ArgParser(prog="auth.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="group", required=True, metavar="<command>")
    bitbucket = sub.add_parser("bitbucket", help="the Bitbucket API token of a workspace")
    actions = bitbucket.add_subparsers(dest="action", required=True, metavar="<action>")
    for name, help_text in (
        ("set-token", "store the token (read from stdin)"),
        ("remove-token", "delete the stored token"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument("workspace", metavar="WORKSPACE")
    sub.add_parser("status", help="show which workspaces have a token")
    return ap


def read_token() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("Bitbucket API token: ").strip()
    return sys.stdin.read().strip()


def cmd_bitbucket(a) -> int:
    name = secret_name(a.workspace)
    if a.action == "set-token":
        token = read_token()
        if not token:
            raise UsageError("no token given: pipe it on stdin or type it at the prompt")
        set_secret(name, token)
        print(f"stored the token for {a.workspace}")
        return 0
    if get_secret(name) is None:
        print(f"no token for {a.workspace}")
        return 0
    delete_secret(name)
    print(f"removed the token for {a.workspace}")
    return 0


def bitbucket_workspaces(cfg: dict) -> list[str]:
    seen: dict[str, None] = {}
    for client in cfg["clients"].values():
        for entry in client.get("bitbucket") or []:
            seen.setdefault(entry["workspace"], None)
    return list(seen)


def cmd_status() -> int:
    cfg = wsconfig.load_config()
    for workspace in bitbucket_workspaces(cfg):
        has = get_secret(secret_name(workspace)) is not None
        print(f"{workspace}: {'token set' if has else 'no token'}")
    return 0


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    if a.group == "bitbucket":
        return cmd_bitbucket(a)
    return cmd_status()


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
