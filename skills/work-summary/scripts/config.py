#!/usr/bin/env python3
"""
config.py - manage the work-summary config (clients, repos, mailboxes, audiences, targets, rules).

    config.py init | show | path | check
    config.py me set --set name=Alex
    config.py settings set --set hours.email_minutes=10 [--set default_client=woodgrove]
    config.py <entity> add KEY [--client C] [--set field=value ...] [--before RULE]
    config.py <entity> list [--client C]
    config.py <entity> show KEY [--client C]
    config.py <entity> update KEY [--client C] --set field=value ...
    config.py <entity> remove KEY [--client C]
    config.py mailbox folders NAME [--sign-in]

Entities: client, repo, author-email, domain, mailbox, jira, bitbucket, transcript-folder
(all but client are scoped: give --client), audience, target, rule.

A --set value is JSON when it parses (true, 10, null, [..], {..}), otherwise a string; a list
field also accepts a,b. Every write is validated first; an invalid config is not saved.
check tests every local source for every client without reading data or signing in, and prints
one line per target in collect.py's format (`ok` means ready), then
`N ready, M skipped, K not configured`. A source with nothing configured for a client is one
`skipped <source> <client> - not configured` line, counted in K, and is not probed.

mailbox folders NAME [--sign-in] lists a mailbox's folder paths, one per line (outlook-desktop: the
running Outlook; graph: the cached sign-in), to choose the `folders` entries from. --sign-in signs a
graph mailbox that has no token cache in for this command, in memory.
Exit: 0 success, 1 runtime error (missing config, invalid change), 2 usage error.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.cli import ArgParser, RuntimeFailure, UsageError, run_main  # noqa: E402
from ws.config import ConfigError  # noqa: E402
from ws.paths import config_path  # noqa: E402

ACTIONS = ["add", "list", "show", "update", "remove"]


def build_parser() -> ArgParser:
    ap = ArgParser(prog="config.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="group", required=True, metavar="<command>")
    sub.add_parser("init", help="create the config file")
    sub.add_parser("show", help="print the whole config")
    sub.add_parser("path", help="print the config file path")
    sub.add_parser("check", help="test every local source for every client")
    for name, help_text in (("me", "the owner's details"), ("settings", "global settings")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("action", choices=["set"])
        p.add_argument("--set", dest="sets", action="append", default=[], metavar="field=value")
    for entity in wsconfig.ENTITIES:
        p = sub.add_parser(entity, help=f"manage {entity} entries")
        p.add_argument("action", choices=ACTIONS + (["folders"] if entity == "mailbox" else []))
        p.add_argument("key", nargs="?", metavar="KEY")
        p.add_argument("--client", help="the client this entry belongs to (scoped entities)")
        p.add_argument("--set", dest="sets", action="append", default=[], metavar="field=value")
        p.add_argument("--before", metavar="RULE", help="rule add: insert before this rule")
        if entity == "mailbox":
            p.add_argument("--sign-in", action="store_true",
                           help="mailbox folders: sign a graph mailbox in now, in memory, when it has no token cache")
    return ap


def commit(cfg: dict) -> None:
    errors = wsconfig.validate_config(cfg)
    if errors:
        raise ConfigError("the change makes the config invalid and was not saved:\n"
                          + "\n".join(f"  - {e}" for e in errors))
    wsconfig.save_config(cfg)


def dump(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_init() -> int:
    path = config_path()
    if path.exists():
        raise ConfigError(f"config already exists at {path}")
    wsconfig.save_config(wsconfig.default_config(), path)
    print(f"created {path}")
    return 0


def cmd_me_settings(a) -> int:
    if not a.sets:
        raise UsageError(f"{a.group} set: give at least one --set field=value")
    cfg = wsconfig.load_config()
    root = cfg[a.group]
    for arg in a.sets:
        name, raw = wsconfig.split_set(arg)
        wsconfig.set_dotted(root, name, wsconfig.parse_json_or_str(raw), a.group)
    commit(cfg)
    print(f"updated {a.group}")
    return 0


def cmd_check() -> int:
    from ws.sources import CONFIGURED, ORDER, PROBES
    from ws.sources.base import SourceState, state_line

    cfg = wsconfig.load_valid_config()
    ready = skipped = not_configured = 0
    for source in ORDER:
        for name, client_cfg in cfg["clients"].items():
            if not CONFIGURED[source](client_cfg):
                states = [SourceState(source, name, "", "skipped", 0, "not configured")]
                not_configured += 1
            else:
                states = PROBES[source](cfg, name, client_cfg)
                ready += sum(1 for s in states if s.status == "ok")
                skipped += sum(1 for s in states if s.status != "ok")
            for state in states:
                print(state_line(state))
    print(f"{ready} ready, {skipped} skipped, {not_configured} not configured")
    return 0


def cmd_mailbox_folders(a) -> int:
    from ws import graph_auth
    from ws.graph_client import GraphError
    from ws.sources import graph as graph_source
    from ws.sources import outlook_com
    from ws.sources.base import SourceUnavailable, TargetUnavailable

    if a.client:
        raise UsageError("mailbox folders: mailbox names are unique; drop --client")
    if a.sets or a.before:
        raise UsageError("mailbox folders takes only NAME (and --sign-in)")
    if not a.key:
        raise UsageError("mailbox folders: NAME is required")
    cfg = wsconfig.load_config()
    mailboxes = [mb for entry in cfg["clients"].values() for mb in entry.get("mailboxes") or []]
    mailbox = next((mb for mb in mailboxes if mb.get("name") == a.key), None)
    if mailbox is None:
        names = ", ".join(mb["name"] for mb in mailboxes) or "none configured"
        raise UsageError(f"no mailbox named {a.key!r} (mailboxes: {names})")
    backend = mailbox.get("backend")
    try:
        if backend == "outlook-desktop":
            paths = outlook_com.mailbox_folder_paths(mailbox["address"])
        elif backend == "graph":
            client = graph_source.signed_in_client(mailbox, graph_auth.plaintext_allowed(cfg), a.sign_in)
            paths = graph_source.folder_paths(client)
        elif backend == "m365-connector":
            raise RuntimeFailure("list folders through the connector")
        else:
            raise RuntimeFailure(f"cannot list the folders of a {backend!r} mailbox")
    except (SourceUnavailable, TargetUnavailable) as exc:
        raise RuntimeFailure(exc.reason) from exc
    except GraphError as exc:
        raise RuntimeFailure(str(exc)) from exc
    for path in paths:
        print(path)
    return 0


def cmd_entity(a) -> int:
    if getattr(a, "sign_in", False) and a.action != "folders":
        raise UsageError("--sign-in only applies to mailbox folders")
    if a.action == "folders":
        return cmd_mailbox_folders(a)
    spec = wsconfig.ENTITIES[a.group]
    if spec.scope == "top" and a.client:
        raise UsageError(f"{spec.name} is not scoped to a client; drop --client")
    if a.before and not (spec.name == "rule" and a.action == "add"):
        raise UsageError("--before only applies to rule add")
    if a.sets and a.action not in ("add", "update"):
        raise UsageError(f"--set does not apply to {a.action}")
    if a.action == "list":
        if a.key:
            raise UsageError("list takes no KEY")
    elif not a.key:
        raise UsageError(f"{spec.name} {a.action}: KEY is required")

    cfg = wsconfig.load_config()
    if a.action == "list":
        for entry in wsconfig.list_entities(cfg, spec.name, a.client):
            print(entry[spec.key])
        return 0
    if a.action == "show":
        dump(wsconfig.get_entity(cfg, spec.name, a.key, a.client))
        return 0
    if a.action == "remove":
        wsconfig.remove_entity(cfg, spec.name, a.key, a.client)
        commit(cfg)
        print(f"removed {spec.name} {a.key}")
        return 0
    values = wsconfig.parse_entity_values(spec.name, a.sets)
    if a.action == "add":
        entry = wsconfig.add_entity(cfg, spec.name, a.key, values, a.client)
        if a.before:
            wsconfig.insert_rule_before(cfg, a.key, a.before)
        commit(cfg)
        zone = ""
        if spec.name == "client":
            zone = f" (time zone {entry['timezone']})" if entry.get("timezone") else " (no time zone set: the machine's zone is used)"
        print(f"added {spec.name} {a.key}{zone}")
    else:
        wsconfig.update_entity(cfg, spec.name, a.key, values, a.client)
        commit(cfg)
        print(f"updated {spec.name} {a.key}")
    return 0


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    if a.group == "init":
        return cmd_init()
    if a.group == "path":
        print(config_path())
        return 0
    if a.group == "show":
        dump(wsconfig.load_config())
        return 0
    if a.group == "check":
        return cmd_check()
    if a.group in ("me", "settings"):
        return cmd_me_settings(a)
    return cmd_entity(a)


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
