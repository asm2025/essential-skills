"""The work-summary config: model, defaults, validation, and entity CRUD.

One JSON file (see ws.paths.config_path). No secrets live in it: tokens and keys are in the OS
keychain. Entities other than client, audience, target, and rule are client-scoped and live
inside the client object, in the containers named in ENTITIES.
"""

import copy
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ws.cli import RuntimeFailure, UsageError
from ws.fsutil import write_json_atomic
from ws.paths import config_path
from ws.report import NEXT_STEPS_REPLACED
from ws.templates import placeholders

VERSION = 1
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_WORK_WEEK = ["mon", "tue", "wed", "thu", "fri"]
DEFAULT_FOLDERS = ["Sent Items", "Inbox", "Inbox/*"]
BACKENDS = ["outlook-desktop", "graph"]
LEVELS = ["full", "summary", "hours"]
ROW_PER = ["report", "client", "item"]
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
RULE_MATCH_KEYS = ["meeting_title", "email_subject", "attendee", "repo_path"]
HOURS_DEFAULTS = {
    "session_gap_minutes": 120,
    "session_lead_in_minutes": 30,
    "email_minutes": 5,
    "round_to_hours": 0.25,
    "long_day_hours": 10,
}


class ConfigError(RuntimeFailure):
    """The config file is missing, unreadable, or invalid."""


# --------------------------------------------------------------------------- entity model

@dataclass(frozen=True)
class FieldSpec:
    """kind: str, list, bool, int, map (name -> string), obj (any JSON object).

    default: used when a field is missing (a callable is called each time; None means null).
    required: the field must be given when the entity is added.
    add_default: overrides default for new entities only (the client's time zone).
    """

    kind: str
    default: Any = None
    required: bool = False
    nullable: bool = False
    add_default: Callable[[], Any] | None = None


@dataclass(frozen=True)
class EntitySpec:
    name: str
    scope: str  # "top" or "client"
    container: str
    key: str
    fields: dict = field(default_factory=dict)
    plain: bool = False  # entries are bare strings in a list, not objects


def _local_zone() -> str:
    """This machine's IANA zone; UTC, with a warning on stderr, when it cannot be found."""
    try:
        import tzlocal
        name = tzlocal.get_localzone_name()
        ZoneInfo(name)
        return name
    except Exception as exc:  # noqa: BLE001 - tzlocal or tzdata missing, or an unknown zone name
        print(
            f"WARNING: cannot find this machine's time zone ({type(exc).__name__}); using UTC. "
            "Set the client's zone with --set timezone=<IANA name>.",
            file=sys.stderr,
        )
        return "UTC"


ENTITIES: dict = {
    "client": EntitySpec("client", "top", "clients", "name", {
        "domains": FieldSpec("list", default=list),
        "timezone": FieldSpec("str", nullable=True, add_default=_local_zone),
        "work_week": FieldSpec("list", default=lambda: list(DEFAULT_WORK_WEEK)),
    }),
    "repo": EntitySpec("repo", "client", "repos", "name", {
        "path": FieldSpec("str", required=True),
    }),
    "author-email": EntitySpec("author-email", "client", "author_emails", "email", plain=True),
    "domain": EntitySpec("domain", "client", "domains", "domain", plain=True),
    "mailbox": EntitySpec("mailbox", "client", "mailboxes", "name", {
        "address": FieldSpec("str", required=True),
        "backend": FieldSpec("str", required=True),
        "folders": FieldSpec("list", default=lambda: list(DEFAULT_FOLDERS)),
        "client_id": FieldSpec("str", nullable=True),
        "teams": FieldSpec("bool", default=True),
        "calendar": FieldSpec("bool", default=True),
        "transcripts": FieldSpec("bool", default=False),
    }),
    "jira": EntitySpec("jira", "client", "jira", "site", {
        "projects": FieldSpec("list", default=list),
    }),
    "bitbucket": EntitySpec("bitbucket", "client", "bitbucket", "workspace", {
        "email": FieldSpec("str", required=True),
    }),
    "transcript-folder": EntitySpec("transcript-folder", "client", "transcript_folders", "path", plain=True),
    "audience": EntitySpec("audience", "top", "audiences", "name", {
        "clients": FieldSpec("map", default=dict),
        "draft_mailbox": FieldSpec("str", nullable=True),
    }),
    "target": EntitySpec("target", "top", "targets", "name", {
        "sheet": FieldSpec("str", nullable=True),
        "header_row": FieldSpec("int", default=1),
        "row_per": FieldSpec("str", default="report"),
        "section": FieldSpec("str", nullable=True),
        "columns": FieldSpec("map", default=dict),
    }),
    "rule": EntitySpec("rule", "top", "rules", "name", {
        "match": FieldSpec("obj", required=True),
        "client": FieldSpec("str", required=True),
    }),
}

# Client fields that are not entities of their own, with their defaults (for load_config).
CLIENT_LISTS = ["domains", "author_emails", "repos", "mailboxes", "jira", "bitbucket", "transcript_folders"]


def _default_value(spec: FieldSpec):
    return spec.default() if callable(spec.default) else copy.deepcopy(spec.default)


# --------------------------------------------------------------------------- defaults, load, save

def default_config() -> dict:
    return {
        "version": VERSION,
        "me": {"name": None},
        "settings": {
            "output_dir": None,
            "default_client": None,
            "allow_plaintext_token_cache": False,
            "hours": dict(HOURS_DEFAULTS),
        },
        "clients": {},
        "audiences": {},
        "targets": {},
        "rules": [],
    }


def _fill(target: dict, defaults: dict) -> None:
    for key, value in defaults.items():
        if key not in target:
            target[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(target[key], dict):
            _fill(target[key], value)


def _fill_entity(obj: Any, spec: EntitySpec) -> None:
    if isinstance(obj, dict):
        for name, fspec in spec.fields.items():
            if name not in obj and not fspec.required:
                obj[name] = _default_value(fspec)


def fill_defaults(cfg: dict) -> dict:
    """Fill missing fields in place (never overwrites a present field) and return cfg."""
    _fill(cfg, default_config())
    for client in cfg["clients"].values() if isinstance(cfg.get("clients"), dict) else []:
        if not isinstance(client, dict):
            continue
        _fill_entity(client, ENTITIES["client"])
        for name in CLIENT_LISTS:
            client.setdefault(name, [])
        for item_entity in ("mailbox", "jira"):
            spec = ENTITIES[item_entity]
            for item in client[spec.container] if isinstance(client[spec.container], list) else []:
                _fill_entity(item, spec)
    for spec_name in ("audience", "target"):
        spec = ENTITIES[spec_name]
        container = cfg[spec.container]
        for obj in container.values() if isinstance(container, dict) else []:
            _fill_entity(obj, spec)
    return cfg


def load_config(path: Path | None = None) -> dict:
    path = Path(path) if path is not None else config_path()
    if not path.exists():
        raise ConfigError(f"no config at {path}; run config.py init")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read the config at {path}: {exc}") from exc
    if not isinstance(cfg, dict):
        raise ConfigError(f"the config at {path} is not a JSON object")
    return fill_defaults(cfg)


def save_config(cfg: dict, path: Path | None = None) -> None:
    path = Path(path) if path is not None else config_path()
    write_json_atomic(path, cfg, what=f"the config at {path}")


# --------------------------------------------------------------------------- validation

def _is_str(v) -> bool:
    return isinstance(v, str) and v.strip() != ""


def _is_str_list(v) -> bool:
    return isinstance(v, list) and all(_is_str(x) for x in v)


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _valid_name(value) -> bool:
    """A client or mailbox name: it becomes a file or folder name, so only letters, digits, . _ -."""
    return isinstance(value, str) and NAME_RE.match(value) is not None


def _check_unique_names(names, what: str, add) -> None:
    """Names that differ only by case (they would share a file on Windows and macOS) are duplicates."""
    seen: dict = {}
    for name in names:
        if isinstance(name, str):
            first = seen.setdefault(name.casefold(), name)
            if first != name:
                add(f"{what} names {first!r} and {name!r} differ only by case")


def _validate_settings(cfg: dict, clients: dict, add) -> None:
    me = cfg.get("me")
    if not isinstance(me, dict):
        add("me must be an object")
    elif me.get("name") is not None and not _is_str(me["name"]):
        add("me.name must be a non-empty string")

    settings = cfg.get("settings")
    if not isinstance(settings, dict):
        add("settings must be an object")
        return
    for key in ("output_dir", "default_client"):
        if settings.get(key) is not None and not _is_str(settings[key]):
            add(f"settings.{key} must be a string or null")
    if _is_str(settings.get("default_client")) and settings["default_client"] not in clients:
        add(f"settings.default_client {settings['default_client']!r} is not a configured client")
    if not isinstance(settings.get("allow_plaintext_token_cache"), bool):
        add("settings.allow_plaintext_token_cache must be true or false")
    hours = settings.get("hours")
    if not isinstance(hours, dict):
        add("settings.hours must be an object")
        return
    for key in HOURS_DEFAULTS:
        value = hours.get(key)
        if not _is_number(value) or value <= 0:
            add(f"settings.hours.{key} must be a positive number, got {value!r}")


# Not ws.items' pattern: this module cannot import ws.items (a cycle through ws.period).
_BARE_ADDRESS = re.compile(r'[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+')


def _validate_mailbox(mb: dict, where: str, add) -> None:
    label = f"{where}: mailbox {mb['name']!r}"
    if not _valid_name(mb["name"]):
        add(f"{label}: the name may use only letters, digits, '.', '_' and '-', and starts with a letter or digit")
    if not _is_str(mb.get("address")) or not _BARE_ADDRESS.fullmatch(mb["address"]):
        add(f"{label}: address must be a bare email address such as name@example.com")
    if mb.get("backend") not in BACKENDS:
        add(f"{label}: backend must be one of {', '.join(BACKENDS)}, got {mb.get('backend')!r}")
    if not _is_str_list(mb.get("folders")):
        add(f"{label}: folders must be a list of strings")
    if mb.get("client_id") is not None and not _is_str(mb["client_id"]):
        add(f"{label}: client_id must be a string or null")
    for flag in ("teams", "calendar", "transcripts"):
        if not isinstance(mb.get(flag), bool):
            add(f"{label}: {flag} must be true or false")
    if mb.get("transcripts") is True and mb.get("backend") != "graph":
        add(f"{label}: transcripts needs the graph backend, not {mb.get('backend')!r}")


def _validate_client(cname: str, client: dict, mailbox_names: dict, mailbox_addresses: dict, add) -> None:
    where = f"client {cname!r}"
    if not _valid_name(cname):
        add(f"{where}: the name may use only letters, digits, '.', '_' and '-', and starts with a letter or digit")
    if not _is_str_list(client.get("domains")):
        add(f"{where}: domains must be a list of strings")
    tz = client.get("timezone")
    if tz is not None:
        try:
            if not _is_str(tz):
                raise ZoneInfoNotFoundError(tz)
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            add(f"{where}: unknown time zone {tz!r}")
    ww = client.get("work_week")
    if not isinstance(ww, list) or not ww:
        add(f"{where}: work_week must be a non-empty list of days ({', '.join(WEEKDAYS)})")
    else:
        bad = [d for d in ww if d not in WEEKDAYS]
        if bad:
            add(f"{where}: unknown work_week day(s) {', '.join(map(repr, bad))}; use {', '.join(WEEKDAYS)}")
        if len(set(ww)) != len(ww):
            add(f"{where}: work_week lists a day twice")
    if not _is_str_list(client.get("author_emails")):
        add(f"{where}: author_emails must be a list of strings")
    if not _is_str_list(client.get("transcript_folders")):
        add(f"{where}: transcript_folders must be a list of strings")

    def objects(container: str, key: str):
        items = client.get(container)
        if not isinstance(items, list):
            add(f"{where}: {container} must be a list")
            return []
        seen, good = set(), []
        for i, item in enumerate(items):
            if not isinstance(item, dict) or not _is_str(item.get(key)):
                add(f"{where}: {container}[{i}] needs a {key}")
                continue
            if item[key] in seen:
                add(f"{where}: duplicate {container} {key} {item[key]!r}")
            seen.add(item[key])
            good.append(item)
        return good

    for repo in objects("repos", "name"):
        if not _is_str(repo.get("path")):
            add(f"{where}: repo {repo['name']!r} needs a path")
    for mb in objects("mailboxes", "name"):
        mname = mb["name"]
        if mname.casefold() in mailbox_names:
            add(f"duplicate mailbox name {mname!r} (in clients {mailbox_names[mname.casefold()]!r} and {cname!r})")
        mailbox_names.setdefault(mname.casefold(), cname)
        _validate_mailbox(mb, where, add)
        address = mb.get("address")
        if _is_str(address):
            # across clients only: one client's outlook-desktop and graph mailboxes may share an address
            key = address.lower()
            owner = mailbox_addresses.setdefault(key, cname)
            if owner != cname:
                add(f"duplicate mailbox address {key!r} (in clients {owner!r} and {cname!r})")
    for jira in objects("jira", "site"):
        if not _is_str_list(jira.get("projects")):
            add(f"{where}: jira {jira['site']!r}: projects must be a list of strings")
    for bb in objects("bitbucket", "workspace"):
        if not _is_str(bb.get("email")):
            add(f"{where}: bitbucket {bb['workspace']!r} needs an email")


def _check_no_shared_values(
    clients: dict, field: str, normalize, what: str, add, across_clients: bool = True
) -> None:
    """A value may be listed once, compared without case; across clients too when `across_clients`.

    A domain belongs to one client (it assigns mail and meetings). An author email does not: one
    personal git address may be the owner's on several clients, so only a repeat inside one client
    is an error.
    """
    owners: dict = {}
    for cname, client in clients.items():
        if not isinstance(client, dict) or not _is_str_list(client.get(field)):
            continue
        for value in client[field]:
            key = normalize(value) if across_clients else (cname, normalize(value))
            if key in owners:
                where = "twice in" if owners[key] == cname else f"in clients {owners[key]!r} and"
                tail = "; each belongs to one client" if across_clients else ""
                add(f"{what} {value!r} is listed {where} {cname!r}{tail}")
            else:
                owners[key] = cname


def _validate_clients(clients: dict, add) -> None:
    mailbox_names: dict = {}
    mailbox_addresses: dict = {}
    for cname, client in clients.items():
        if not isinstance(client, dict):
            add(f"client {cname!r} must be an object")
            continue
        _validate_client(cname, client, mailbox_names, mailbox_addresses, add)
    _check_unique_names(clients, "client", add)
    _check_no_shared_values(clients, "domains", lambda d: d.strip().lower().lstrip("@"), "domain", add)
    _check_no_shared_values(clients, "author_emails", lambda e: e.strip().lower(), "author email", add, across_clients=False)


def iter_mailboxes(clients: dict):
    """(client name, mailbox) for every mailbox object under every client, in config order. What is not
    a mailbox object is skipped, so this also walks a hand-edited config before it is validated."""
    for cname, client in clients.items():
        mailboxes = client.get("mailboxes") if isinstance(client, dict) else None
        for mb in mailboxes if isinstance(mailboxes, list) else []:
            if isinstance(mb, dict):
                yield cname, mb


def _mailbox_backends(clients: dict) -> dict:
    """Mailbox name to backend, over every client's mailboxes."""
    return {mb["name"]: mb.get("backend") for _, mb in iter_mailboxes(clients) if _is_str(mb.get("name"))}


def _validate_draft_mailbox(aname: str, draft, backends: dict, add) -> None:
    """The mailbox an audience's drafts come from: any outlook-desktop mailbox, under any client."""
    label = f"audience {aname!r}: draft_mailbox {draft!r}"
    if not _is_str(draft):
        add(f"audience {aname!r}: draft_mailbox must be a mailbox name or null, got {draft!r}")
    elif draft not in backends:
        add(f"{label} is not a mailbox in the config")
    elif backends[draft] in BACKENDS and backends[draft] != "outlook-desktop":
        # a missing or unknown backend is reported by the mailbox's own check
        add(f"{label} needs the outlook-desktop backend, not {backends[draft]!r}")


def _validate_audiences(audiences, clients: dict, add) -> None:
    if not isinstance(audiences, dict):
        add("audiences must be an object")
        return
    backends = _mailbox_backends(clients)
    for aname, aud in audiences.items():
        if not isinstance(aud, dict) or not isinstance(aud.get("clients"), dict):
            add(f"audience {aname!r}: needs a clients object")
            continue
        for cname, level in aud["clients"].items():
            if cname not in clients:
                add(f"audience {aname!r}: unknown client {cname!r}")
            if level not in LEVELS:
                add(f"audience {aname!r}: level for {cname!r} must be one of {', '.join(LEVELS)}, got {level!r}")
        if aud.get("draft_mailbox") is not None:
            _validate_draft_mailbox(aname, aud["draft_mailbox"], backends, add)


def _validate_targets(targets, add) -> None:
    """Besides the shape, refuse a target that still names the removed `next_steps` section (as
    `section` or as a `{next_steps}` placeholder) with the replacement hint. Every script that loads the
    validated config (`load_valid_config`) is stopped by it, not only `config.py`; other fields
    stay checked at render time."""
    if not isinstance(targets, dict):
        add("targets must be an object")
        return
    for tname, t in targets.items():
        label = f"target {tname!r}"
        if not isinstance(t, dict):
            add(f"{label} must be an object")
            continue
        if t.get("sheet") is not None and not _is_str(t["sheet"]):
            add(f"{label}: sheet must be a string or null")
        hr = t.get("header_row")
        if not isinstance(hr, int) or isinstance(hr, bool) or hr < 1:
            add(f"{label}: header_row must be a whole number of 1 or more, got {hr!r}")
        if t.get("row_per") not in ROW_PER:
            add(f"{label}: row_per must be one of {', '.join(ROW_PER)}, got {t.get('row_per')!r}")
        if t.get("row_per") == "item" and not _is_str(t.get("section")):
            add(f"{label}: row_per item needs a section")
        if t.get("section") is not None and not _is_str(t["section"]):
            add(f"{label}: section must be a string or null")
        cols = t.get("columns")
        if not isinstance(cols, dict) or not all(isinstance(v, str) for v in cols.values()):
            add(f"{label}: columns must map column names to template strings")
            cols = {}
        if t.get("section") == "next_steps":
            add(f"{label}: section {NEXT_STEPS_REPLACED}")
        for column, template in cols.items():
            if "next_steps" in placeholders(template):
                add(f"{label}: column {column!r}: {NEXT_STEPS_REPLACED}")


def _validate_rules(rules, clients: dict, add) -> None:
    if not isinstance(rules, list):
        add("rules must be a list")
        return
    seen = set()
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict) or not _is_str(rule.get("name")):
            add(f"rules[{i}] needs a name")
            continue
        label = f"rule {rule['name']!r}"
        if rule["name"] in seen:
            add(f"duplicate rule name {rule['name']!r}")
        seen.add(rule["name"])
        match = rule.get("match")
        if not isinstance(match, dict) or not match:
            add(f"{label}: match must be a non-empty object")
        else:
            for key, value in match.items():
                if key not in RULE_MATCH_KEYS:
                    add(f"{label}: unknown match key {key!r}; use {', '.join(RULE_MATCH_KEYS)}")
                elif not _is_str(value):
                    add(f"{label}: match {key} must be a non-empty string")
        client = rule.get("client")
        if not _is_str(client) or client not in clients:
            add(f"{label}: unknown client {client!r}")


def validate_config(cfg: dict) -> list:
    """One message per problem; an empty list means the config is valid."""
    errors: list = []
    add = errors.append
    if cfg.get("version") != VERSION:
        add(f"version must be {VERSION}, got {cfg.get('version')!r}")
    clients = cfg.get("clients")
    if not isinstance(clients, dict):
        add("clients must be an object")
        clients = {}
    _validate_settings(cfg, clients, add)
    _validate_clients(clients, add)
    _validate_audiences(cfg.get("audiences"), clients, add)
    _validate_targets(cfg.get("targets"), add)
    _validate_rules(cfg.get("rules"), clients, add)
    return errors


def load_valid_config(path: Path | None = None) -> dict:
    """`load_config`, then `validate_config`: a hand-edited config with a mistake stops the script
    with one message that lists every problem, instead of a traceback somewhere later."""
    cfg = load_config(path)
    errors = validate_config(cfg)
    if errors:
        where = Path(path) if path is not None else config_path()
        raise ConfigError(
            f"the config at {where} is invalid; fix it with config.py or by hand:\n"
            + "\n".join(f"  - {e}" for e in errors)
        )
    return cfg


# --------------------------------------------------------------------------- entity CRUD

def _spec(entity: str) -> EntitySpec:
    try:
        return ENTITIES[entity]
    except KeyError:
        raise UsageError(f"unknown entity {entity!r}; use {', '.join(ENTITIES)}") from None


def _container(cfg: dict, spec: EntitySpec, client: str | None):
    """The dict or list that holds this entity's entries."""
    if spec.scope == "top":
        return cfg[spec.container]
    if not client:
        raise UsageError(f"{spec.name} is scoped to a client; give --client")
    if client not in cfg["clients"]:
        raise UsageError(f"unknown client {client!r}")
    return cfg["clients"][client].setdefault(spec.container, [])


def _position(container, spec: EntitySpec, key: str):
    """The index (list) or key (dict) of an entry, or None."""
    if isinstance(container, dict):
        return key if key in container else None
    for i, item in enumerate(container):
        if (item if spec.plain else item.get(spec.key)) == key:
            return i
    return None


def _entry(spec: EntitySpec, key: str, stored) -> dict:
    """The entry as a dict that includes its key (plain entries become {key: value})."""
    if spec.plain:
        return {spec.key: key}
    out = {spec.key: key}
    out.update(copy.deepcopy(stored))
    return out


def _check_fields(spec: EntitySpec, values: dict) -> None:
    if spec.plain and values:
        raise UsageError(f"{spec.name} has no fields to set")
    for name in values:
        if name == spec.key:
            raise UsageError(f"{spec.name}: {spec.key} is the positional KEY, not a --set field")
        if name not in spec.fields:
            raise UsageError(f"{spec.name}: unknown field {name!r}; fields are {', '.join(spec.fields) or 'none'}")


def _coerce(spec: EntitySpec, name: str, value: Any) -> Any:
    """Check a parsed value's type for one field, so a wrong type is a usage error."""
    f = spec.fields[name]
    where = f"{spec.name}.{name}"
    if value is None:
        if f.nullable:
            return None
        raise UsageError(f"{where} cannot be null")
    ok = {
        "str": isinstance(value, str),
        "list": isinstance(value, list),
        "bool": isinstance(value, bool),
        "int": isinstance(value, int) and not isinstance(value, bool),
        "map": isinstance(value, dict),
        "obj": isinstance(value, dict),
    }[f.kind]
    if not ok:
        raise UsageError(f"{where} must be a {f.kind}, got {value!r}")
    return value


def add_entity(cfg: dict, entity: str, key: str, values: dict, client: str | None) -> dict:
    spec = _spec(entity)
    _check_fields(spec, values)
    container = _container(cfg, spec, client)
    if not _is_str(key):
        raise UsageError(f"{spec.name}: KEY must not be empty")
    if _position(container, spec, key) is not None:
        raise UsageError(f"{spec.name} {key!r} already exists")
    values = {n: _coerce(spec, n, v) for n, v in values.items()}
    stored: dict = {}
    for name, f in spec.fields.items():
        if name in values:
            stored[name] = values[name]
        elif f.required:
            raise UsageError(f"{spec.name}: --set {name}=... is required")
        elif f.add_default is not None:
            stored[name] = f.add_default()
        else:
            stored[name] = _default_value(f)
    if spec.name == "client":
        for list_name in CLIENT_LISTS:
            stored.setdefault(list_name, [])
    if spec.plain:
        container.append(key)
    elif isinstance(container, dict):
        container[key] = stored
    else:
        container.append({spec.key: key, **stored})
    return _entry(spec, key, None if spec.plain else stored)


def update_entity(cfg: dict, entity: str, key: str, values: dict, client: str | None) -> dict:
    spec = _spec(entity)
    if spec.plain:
        raise UsageError(f"{spec.name} has no fields to update; remove it and add the new value")
    _check_fields(spec, values)
    if not values:
        raise UsageError(f"{spec.name} update: give at least one --set field=value")
    container = _container(cfg, spec, client)
    pos = _position(container, spec, key)
    if pos is None:
        raise UsageError(f"unknown {spec.name} {key!r}")
    stored = container[pos]
    for name, value in values.items():
        stored[name] = _coerce(spec, name, value)
    return _entry(spec, key, stored)


def remove_entity(cfg: dict, entity: str, key: str, client: str | None) -> None:
    spec = _spec(entity)
    container = _container(cfg, spec, client)
    pos = _position(container, spec, key)
    if pos is None:
        raise UsageError(f"unknown {spec.name} {key!r}")
    del container[pos]


def get_entity(cfg: dict, entity: str, key: str, client: str | None) -> dict:
    spec = _spec(entity)
    container = _container(cfg, spec, client)
    pos = _position(container, spec, key)
    if pos is None:
        raise UsageError(f"unknown {spec.name} {key!r}")
    return _entry(spec, key, None if spec.plain else container[pos])


def list_entities(cfg: dict, entity: str, client: str | None) -> list:
    spec = _spec(entity)
    container = _container(cfg, spec, client)
    if isinstance(container, dict):
        return [_entry(spec, k, v) for k, v in container.items()]
    return [_entry(spec, item, None) if spec.plain else _entry(spec, item[spec.key], item) for item in container]


def insert_rule_before(cfg: dict, name: str, before: str) -> None:
    """Move the (just added, last) rule `name` so it comes before rule `before`."""
    rules = cfg["rules"]
    if before == name:
        raise UsageError(f"--before: rule {name!r} cannot be placed before itself")
    target = next((i for i, r in enumerate(rules) if r["name"] == before), None)
    if target is None:
        raise UsageError(f"--before: unknown rule {before!r}")
    rule = rules.pop(next(i for i, r in enumerate(rules) if r["name"] == name))
    rules.insert(target, rule)


# --------------------------------------------------------------------------- me and settings

def set_dotted(root: dict, dotted: str, value: Any, allowed_root: str) -> None:
    """Set root[a][b]... = value where the whole path must exist already."""
    node, parts = root, dotted.split(".")
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            raise UsageError(f"{allowed_root}: unknown setting {dotted!r}")
        node = node[part]
    if parts[-1] not in node or isinstance(node[parts[-1]], dict):
        raise UsageError(f"{allowed_root}: unknown setting {dotted!r}")
    node[parts[-1]] = value


# --------------------------------------------------------------------------- --set parsing

def parse_json_or_str(raw: str) -> Any:
    """A --set value is JSON when it parses (true, 10, null, [..], {..}), else a string."""
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def split_set(arg: str) -> tuple:
    """'field=value' to (field, value); only the first '=' separates them."""
    name, sep, raw = arg.partition("=")
    if not sep or not name.strip():
        raise UsageError(f"--set expects field=value, got {arg!r}")
    return name.strip(), raw


def parse_field_value(spec: EntitySpec, name: str, raw: str) -> Any:
    """Parse one --set value for an entity field, by the field's kind."""
    kind = spec.fields[name].kind
    parsed = parse_json_or_str(raw)
    if kind == "list":
        if isinstance(parsed, list):
            return parsed
        return [part.strip() for part in raw.split(",") if part.strip()]
    if kind == "str":
        return parsed if isinstance(parsed, str) or parsed is None else raw
    if kind == "map" and not isinstance(parsed, dict) and "=" in raw:
        pairs = [p.partition("=") for p in raw.split(",") if p.strip()]
        return {k.strip(): v.strip() for k, _, v in pairs}
    return parsed


def parse_entity_values(entity: str, sets: list) -> dict:
    spec = _spec(entity)
    values: dict = {}
    for arg in sets:
        name, raw = split_set(arg)
        if name not in spec.fields:
            _check_fields(spec, {name: raw})  # raises the right UsageError
        values[name] = parse_field_value(spec, name, raw)
    return values
