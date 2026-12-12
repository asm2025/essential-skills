#!/usr/bin/env python3
"""
config.py - manage the work-summary config (clients, repos, mailboxes, audiences, targets, rules).

    config.py init | show | path
    config.py me set --set name=Ahmed
    config.py settings set --set hours.email_minutes=10 [--set default_client=vigilix]
    config.py <entity> add KEY [--client C] [--set field=value ...] [--before RULE]
    config.py <entity> list [--client C]
    config.py <entity> show KEY [--client C]
    config.py <entity> update KEY [--client C] --set field=value ...
    config.py <entity> remove KEY [--client C]

Entities: client, repo, author-email, domain, mailbox, jira, bitbucket, transcript-folder
(all but client are scoped: give --client), audience, target, rule.

A --set value is JSON when it parses (true, 10, null, [..], {..}), otherwise a string; a list
field also accepts a,b. Every write is validated first; an invalid config is not saved.
Exit: 0 success, 1 runtime error (missing config, invalid change), 2 usage error.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.cli import ArgParser, UsageError, run_main  # noqa: E402
from ws.config import ConfigError  # noqa: E402
from ws.paths import config_path  # noqa: E402

ACTIONS = ["add", "list", "show", "update", "remove"]


def build_parser() -> ArgParser:
    ap = ArgParser(prog="config.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="group", required=True, metavar="<command>")
    sub.add_parser("init", help="create the config file")
    sub.add_parser("show", help="print the whole config")
    sub.add_parser("path", help="print the config file path")
    for name, help_text in (("me", "the owner's details"), ("settings", "global settings")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("action", choices=["set"])
        p.add_argument("--set", dest="sets", action="append", default=[], metavar="field=value")
    for entity in wsconfig.ENTITIES:
        p = sub.add_parser(entity, help=f"manage {entity} entries")
        p.add_argument("action", choices=ACTIONS)
        p.add_argument("key", nargs="?", metavar="KEY")
        p.add_argument("--client", help="the client this entry belongs to (scoped entities)")
        p.add_argument("--set", dest="sets", action="append", default=[], metavar="field=value")
        p.add_argument("--before", metavar="RULE", help="rule add: insert before this rule")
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


def cmd_entity(a) -> int:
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
        wsconfig.add_entity(cfg, spec.name, a.key, values, a.client)
        if a.before:
            wsconfig.insert_rule_before(cfg, a.key, a.before)
        commit(cfg)
        print(f"added {spec.name} {a.key}")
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
    if a.group in ("me", "settings"):
        return cmd_me_settings(a)
    return cmd_entity(a)


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
