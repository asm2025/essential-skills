#!/usr/bin/env python3
"""
collect.py - read the local sources (git, ...) for a period into a run folder.

    collect.py run [--period W | --from D --to D] [--clients a,b] [--sources s,t]
                   [--run DIR] [--deep] [--upcoming-days N] [--sign-in [MAILBOX,...]]
    collect.py note --run DIR --source S --client C --status ok|skipped [--count N] [--reason R]
    collect.py cleanup --run DIR

run resolves the period for each client (its time zone and work week), calls each source's reader,
and writes DIR (default: a new temp folder): run.json (the periods), items-<source>.jsonl, and
sources.json (one state per source, client, and target). It prints RUN=<dir> and one line per
state: `<status> <source> <client> [<target>] <count> items | - <reason>`. A source with nothing
configured for a client, or a target that cannot be read, is `skipped`; the exit is still 0. An
unexpected error in a reader is `skipped` too (`- error: <Type>: <message>`), and sources.json is
written after each source, so the run goes on and render still has its states. A meeting that
starts after the run's start time gets the `upcoming` flag here whatever the reader did, so `--to`
today or later never counts a meeting that has not happened.

--period is one of today, yesterday, this-week (default), last-week, this-month, last-month,
standup. --from and --to (YYYY-MM-DD, inclusive) replace it. --upcoming-days N also records
the end of the next N workdays per client (0: the end of today) for the calendar readers.

--sign-in is for a Graph mailbox with no token cache on this machine (no OS-encrypted store, and
settings.allow_plaintext_token_cache off): the owner signs in during the run (a browser window, or
a device code on stderr), the token stays in memory for this run only, and the next run asks again.
With no value it applies to every Graph mailbox of the chosen clients that has no token cache; a
mailbox that has a cache is signed in with `auth.py login` as before.

--run DIR must be a new folder or an empty one: a folder with anything in it is refused, so a run never
mixes with an earlier run's files or with a folder that is not a run folder.

note adds a state for a source read outside this script (a connector); `--status skipped` needs
--reason. cleanup deletes a run
folder, and only a folder that holds run.json and nothing but the files a run makes (a foreign file
or folder in it makes cleanup refuse and delete nothing).
Exit: 0 success, 1 runtime error, 2 usage error.
"""

import argparse
import json
import shutil
import sys
import tempfile
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ws import config as wsconfig  # noqa: E402
from ws.cli import ArgParser, RuntimeFailure, UsageError, run_main  # noqa: E402
from ws.fsutil import write_json_atomic  # noqa: E402
from ws.items import write_items  # noqa: E402
from ws.period import PERIOD_WORDS, client_tz, resolve_period, upcoming_window  # noqa: E402
from ws.remotes import clear_origin_cache  # noqa: E402
from ws.runfolder import RUN_FILE, SOURCES_FILE, foreign_entries  # noqa: E402
from ws.times import parse_source_time  # noqa: E402
from ws.sources import CONFIGURED, READERS  # noqa: E402
from ws.sources.base import (  # noqa: E402
    RunContext,
    SourceState,
    SourceUnavailable,
    TargetUnavailable,
    state_line,
    unexpected_reason,
)


def parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a date (use YYYY-MM-DD)") from None


def non_negative(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return value


def build_parser() -> ArgParser:
    ap = ArgParser(prog="collect.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True, metavar="<command>")
    run = sub.add_parser("run", help="collect the sources into a run folder")
    run.add_argument("--period", metavar="WORD", help=", ".join(PERIOD_WORDS))
    run.add_argument("--from", dest="start", type=parse_date, metavar="YYYY-MM-DD")
    run.add_argument("--to", dest="end", type=parse_date, metavar="YYYY-MM-DD")
    run.add_argument("--clients", metavar="a,b", help="default: every configured client")
    run.add_argument("--sources", metavar="s,t", help=f"default: all of {', '.join(READERS)}")
    run.add_argument("--run", metavar="DIR", help="the run folder, new or empty (default: a new temp folder)")
    run.add_argument("--deep", action="store_true", help="readers may do slower, fuller reads")
    run.add_argument("--upcoming-days", type=non_negative, metavar="N")
    run.add_argument(
        "--sign-in", nargs="?", const="all", metavar="MAILBOX,...",
        help="sign in to Graph mailboxes that have no token cache (default: all of them), in memory, for this run",
    )
    note = sub.add_parser("note", help="add a state for a source read outside this script")
    note.add_argument("--run", required=True, metavar="DIR")
    note.add_argument("--source", required=True)
    note.add_argument("--client", required=True)
    note.add_argument("--status", required=True, choices=["ok", "skipped"])
    note.add_argument("--count", type=non_negative, default=0)
    note.add_argument("--reason")
    cleanup = sub.add_parser("cleanup", help="delete a run folder")
    cleanup.add_argument("--run", required=True, metavar="DIR")
    return ap


def split_names(text: str | None, known, what: str) -> list[str]:
    if text is None:
        return list(known)
    names = [n.strip() for n in text.split(",") if n.strip()]
    if not names:
        raise UsageError(f"--{what}: give at least one name")
    unknown = [n for n in names if n not in known]
    if unknown:
        raise UsageError(f"unknown {what[:-1]} {', '.join(map(repr, unknown))} (one of {', '.join(known)})")
    return list(dict.fromkeys(names))


def sign_in_choice(text: str | None, cfg: dict, clients: list):
    """None (no --sign-in), "all", or the frozenset of the named Graph mailboxes of the chosen clients."""
    if text is None or text == "all":
        return text
    from ws.graph_auth import client_graph_mailboxes

    known = [mb["name"] for name in clients for mb in client_graph_mailboxes(cfg["clients"][name])]
    if not known:
        raise UsageError("--sign-in: the chosen clients have no graph mailbox")
    names = [n.strip() for n in text.split(",") if n.strip()]
    unknown = [n for n in names if n not in known]
    if not names or unknown:
        raise UsageError(
            f"--sign-in: {', '.join(map(repr, unknown)) or 'no name'} is not a graph mailbox of the chosen clients "
            f"(graph mailboxes: {', '.join(known)})"
        )
    return frozenset(names)


def flag_upcoming(items: list, now: datetime) -> list:
    """Items with the `upcoming` flag added to every meeting that starts after `now`.

    Done here, once, whatever the reader did: a period that runs to today or later (`--to`) reads
    events that have not happened yet, and they must never count as work done or as "done".
    """
    out = []
    for item in items:
        start = parse_source_time(item.start)
        if item.kind == "meeting" and "upcoming" not in item.flags and start is not None and start > now:
            item = replace(item, flags=[*item.flags, "upcoming"])
        out.append(item)
    return out


def run_reader(reader, source: str, cfg: dict, client: str, client_cfg: dict, period, ctx: RunContext):
    """Drive one reader: the states it produced and the items it read."""
    states: list[SourceState] = []
    items = []
    try:
        iterator = iter(reader(cfg, client, client_cfg, period, ctx))
        while True:
            try:
                target, found = next(iterator)
            except StopIteration:
                break
            except TargetUnavailable as exc:
                states.append(SourceState(source, client, exc.target, "skipped", 0, exc.reason))
                continue
            items.extend(found)
            states.append(SourceState(source, client, target, "ok", len(found)))
    except SourceUnavailable as exc:
        states.append(SourceState(source, client, "", "skipped", 0, exc.reason))
    except Exception as exc:  # a bug or an odd answer in one reader must not stop the run
        states.append(SourceState(source, client, "", "skipped", 0, unexpected_reason(exc)))
    return states, items


def new_run_folder(text: str | None) -> Path:
    """A new temp folder, or the folder --run names when it does not exist yet or is empty."""
    if not text:
        return Path(tempfile.mkdtemp(prefix="work-summary-"))
    run_dir = Path(text).resolve()
    try:
        if run_dir.exists():
            if not run_dir.is_dir():
                raise RuntimeFailure(f"{run_dir} is a file, not a folder; --run needs a new or empty folder")
            if next(run_dir.iterdir(), None) is not None:
                raise RuntimeFailure(
                    f"{run_dir} is not empty; --run needs a new or empty folder "
                    "(a run never reuses a folder: pick another, or run `collect.py cleanup` on an old run folder)"
                )
        else:
            run_dir.mkdir(parents=True)
    except OSError as exc:
        raise RuntimeFailure(f"cannot use {run_dir}: {exc}") from exc
    return run_dir


def cmd_run(a) -> int:
    cfg = wsconfig.load_valid_config()
    known_clients = list(cfg["clients"])
    if not known_clients:
        raise RuntimeFailure("no clients configured; run config.py client add")
    clients = split_names(a.clients, known_clients, "clients")
    sources = split_names(a.sources, READERS, "sources")
    sign_in = sign_in_choice(a.sign_in, cfg, clients)
    now = datetime.now(timezone.utc)

    # Resolve every period before creating anything, so a usage error leaves no folder behind.
    periods, clients_meta, upcoming_ends = {}, {}, {}
    for name in clients:
        client_cfg = cfg["clients"][name]
        tz = client_tz(client_cfg)
        work_week = client_cfg["work_week"]
        period = resolve_period(a.period, start=a.start, end=a.end, tz=tz, work_week=work_week, now=now)
        periods[name] = period
        upcoming_end = None
        if a.upcoming_days is not None:
            upcoming_ends[name] = upcoming_window(now, tz, work_week, a.upcoming_days)[1]
            upcoming_end = upcoming_ends[name].isoformat()
        clients_meta[name] = {
            "start": period.start.isoformat(),
            "end": period.end.isoformat(),
            "tz": tz.key,
            "workdays": [d.isoformat() for d in period.workdays],
            "upcoming_end": upcoming_end,
        }

    run_dir = new_run_folder(a.run)
    clear_origin_cache()
    run_meta = {
        "created": now.isoformat(),
        "args": {
            "period": a.period,
            "from": a.start.isoformat() if a.start else None,
            "to": a.end.isoformat() if a.end else None,
            "clients": clients,
            "sources": sources,
            "deep": a.deep,
            "upcoming_days": a.upcoming_days,
        },
        "clients": clients_meta,
    }
    write_json(run_dir / RUN_FILE, run_meta)
    print(f"RUN={run_dir}")

    ctx = RunContext(
        run_dir=run_dir, deep=a.deep, now=now, upcoming_end=upcoming_ends if a.upcoming_days is not None else None,
        sign_in=sign_in,
    )
    states: list[SourceState] = []
    try:
        for source in sources:
            source_items = []
            for name in clients:
                client_cfg = cfg["clients"][name]
                if not CONFIGURED[source](client_cfg):
                    new = [SourceState(source, name, "", "skipped", 0, "not configured")]
                else:
                    new, found = run_reader(READERS[source], source, cfg, name, client_cfg, periods[name], ctx)
                    source_items.extend(flag_upcoming(found, now))
                states.extend(new)
                for state in new:
                    print(state_line(state))
            write_items(run_dir / f"items-{source}.jsonl", source_items)
            write_states(run_dir, states)  # after each source: an abort later still leaves the states so far
    finally:
        write_states(run_dir, states)
    return 0


def write_states(run_dir: Path, states: list) -> None:
    write_json(run_dir / SOURCES_FILE, [asdict(s) for s in states])


def write_json(path: Path, data) -> None:
    write_json_atomic(path, data, what=str(path))


def require_run_folder(text: str) -> Path:
    run_dir = Path(text)
    if not (run_dir / RUN_FILE).is_file():
        raise RuntimeFailure(f"{run_dir} is not a work-summary run folder (no {RUN_FILE})")
    return run_dir


def cmd_note(a) -> int:
    if a.status == "skipped" and not (a.reason or "").strip():
        raise UsageError("--status skipped needs --reason (the answer names it on the Sources: line)")
    run_dir = require_run_folder(a.run)
    path = run_dir / SOURCES_FILE
    states = []
    if path.exists():
        try:
            states = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeFailure(f"cannot read {path}: {exc}") from exc
        if not isinstance(states, list) or not all(isinstance(s, dict) for s in states):
            raise RuntimeFailure(f"{path} must hold a JSON list of states; it was not changed")
    reason = a.reason.strip() if a.reason else None
    state = SourceState(a.source, a.client, "", a.status, a.count if a.status == "ok" else 0, reason)
    states.append(asdict(state))
    write_json(path, states)
    print(state_line(state))
    return 0


def cmd_cleanup(a) -> int:
    run_dir = require_run_folder(a.run)
    try:
        foreign = foreign_entries(run_dir)
    except OSError as exc:
        raise RuntimeFailure(f"cannot read {run_dir}: {exc}") from exc
    if foreign:
        raise RuntimeFailure(
            f"{run_dir} holds files that are not run files ({', '.join(foreign)}); "
            "nothing was deleted. Move them out, or delete the folder yourself"
        )
    try:
        shutil.rmtree(run_dir)
    except OSError as exc:
        raise RuntimeFailure(f"cannot delete {run_dir}: {exc}") from exc
    print(f"deleted {run_dir}")
    return 0


def main(argv) -> int:
    a = build_parser().parse_args(argv)
    if a.command == "run":
        return cmd_run(a)
    if a.command == "note":
        return cmd_note(a)
    return cmd_cleanup(a)


if __name__ == "__main__":
    sys.exit(run_main(main, sys.argv[1:]))
