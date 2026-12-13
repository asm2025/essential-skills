#!/usr/bin/env python3
"""
auth.py - keep the secrets the readers need: Bitbucket API tokens and Microsoft Graph sign-ins.

    auth.py bitbucket set-token WORKSPACE      read the token from stdin (a prompt on a terminal)
    auth.py bitbucket remove-token WORKSPACE
    auth.py login MAILBOX [--device-code]      sign a `graph` mailbox in (a browser opens; the owner
                                               finishes the sign-in there)
    auth.py logout MAILBOX                     remove the mailbox's cached sign-in
    auth.py status                             one line per Bitbucket workspace and Graph mailbox

Bitbucket tokens live in the OS keychain (service work-summary, name bitbucket:<workspace>). Graph
tokens live in an encrypted msal cache, <home>/tokens/<mailbox>.bin (a plain file only when
settings.allow_plaintext_token_cache is true). With neither, `collect.py run --sign-in` signs in for
one run and keeps the token in memory only. A token is never taken as an argument and never
printed. login, logout, and status read the config, so they need one (config.py init).
Exit: 0 success, 1 runtime error, 2 usage error.
"""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws import graph_auth  # noqa: E402
from ws.cli import ArgParser, UsageError, run_main  # noqa: E402
from ws.keychain import delete_secret, get_secret, secret_name, set_secret  # noqa: E402
from ws.paths import config_path  # noqa: E402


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
    login = sub.add_parser("login", help="sign a graph mailbox in")
    login.add_argument("mailbox", metavar="MAILBOX")
    login.add_argument("--device-code", action="store_true", help="use the device code flow, not the browser")
    logout = sub.add_parser("logout", help="remove a graph mailbox's cached sign-in")
    logout.add_argument("mailbox", metavar="MAILBOX")
    sub.add_parser("status", help="show which workspaces have a token and which mailboxes are signed in")
    return ap


def read_token() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("Bitbucket API token: ").strip()
    return sys.stdin.read().strip()


def bitbucket_workspaces(cfg: dict) -> list[str]:
    seen: dict[str, None] = {}
    for client in cfg["clients"].values():
        for entry in client.get("bitbucket") or []:
            seen.setdefault(entry["workspace"], None)
    return list(seen)


def resolve_workspace(name: str) -> str:
    """The workspace as the config spells it (matched case-insensitively), else as given.

    The reader and `status` look a token up under the configured spelling, so a token stored under
    another casing would never be found. With no config file the name is used as typed.
    """
    if config_path().exists():
        for configured in bitbucket_workspaces(wsconfig.load_config()):
            if configured.lower() == name.lower():
                return configured
    return name


def cmd_bitbucket(a) -> int:
    workspace = resolve_workspace(a.workspace)
    name = secret_name("bitbucket", workspace)
    if a.action == "set-token":
        token = read_token()
        if not token:
            raise UsageError("no token given: pipe it on stdin or type it at the prompt")
        set_secret(name, token)
        print(f"stored the token for {workspace}")
        return 0
    if get_secret(name) is None:
        print(f"no token for {workspace}")
        return 0
    delete_secret(name)
    print(f"removed the token for {workspace}")
    return 0


def find_graph_mailbox(cfg: dict, name: str) -> dict:
    for client in cfg["clients"].values():
        for mailbox in client.get("mailboxes") or []:
            if mailbox["name"] == name:
                if mailbox.get("backend") != graph_auth.BACKEND:
                    raise UsageError(
                        f"mailbox {name!r} uses the {mailbox.get('backend')} backend: only graph mailboxes sign in here"
                    )
                return mailbox
    raise UsageError(f"no mailbox named {name!r} in the config")


def cmd_login(a) -> int:
    cfg = wsconfig.load_valid_config()
    mailbox = find_graph_mailbox(cfg, a.mailbox)
    kind = graph_auth.login(mailbox, graph_auth.plaintext_allowed(cfg), a.device_code)
    print(f"signed in to {mailbox['address']} (token cache: {kind})")
    return 0


def cmd_logout(a) -> int:
    cfg = wsconfig.load_valid_config()
    mailbox = find_graph_mailbox(cfg, a.mailbox)
    if graph_auth.logout(mailbox):
        print(f"signed out of {mailbox['address']}")
    else:
        print(f"no stored sign-in for {mailbox['name']}")
    return 0


def cmd_status() -> int:
    cfg = wsconfig.load_valid_config()
    for workspace in bitbucket_workspaces(cfg):
        has = get_secret(secret_name("bitbucket", workspace)) is not None
        print(f"{workspace}: {'token set' if has else 'no token'}")
    plaintext = graph_auth.plaintext_allowed(cfg)
    for mailbox in graph_auth.graph_mailboxes(cfg):
        name = mailbox["name"]
        try:
            if graph_auth.is_signed_in(mailbox, plaintext):
                print(f"{name}: signed in")
            elif graph_auth.token_store_kind(mailbox, plaintext) == "none":
                print(f"{name}: not signed in ({graph_auth.NO_CACHE_HELP})")
            else:
                print(f"{name}: not signed in")
        except graph_auth.GraphAuthError as exc:
            print(f"{name}: error: {exc}")
    return 0


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    if a.group == "bitbucket":
        return cmd_bitbucket(a)
    if a.group == "login":
        return cmd_login(a)
    if a.group == "logout":
        return cmd_logout(a)
    return cmd_status()


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
