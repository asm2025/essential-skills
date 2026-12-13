"""The reader protocol shared by every source, and the state a run records for each target.

A reader is a callable `reader(cfg, client, client_cfg, period, ctx)` that returns an iterable of
`(target, items)` pairs, one per target (a repo, a workspace, a mailbox, a folder).

- It raises `SourceUnavailable` when the whole source cannot be read for the client.
- A target it cannot read is reported with `TargetUnavailable(target, reason)` raised from the
  iterator. A plain generator ends when it raises, so a reader that must go on to the next target
  returns a `TargetIterator`, whose `__next__` raises for one target and still serves the next.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Iterator, Literal

from ws.items import Item
from ws.period import Period
from ws.sources.text import one_line


class SourceUnavailable(Exception):
    """The whole source cannot be read for this client."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class TargetUnavailable(Exception):
    """One target (a repo, a workspace, a folder) cannot be read; the others still can."""

    def __init__(self, target: str, reason: str):
        super().__init__(f"{target}: {reason}")
        self.target = target
        self.reason = reason


@dataclass
class SourceState:
    """What a run did for one source and client (and target, when the source has several)."""

    source: str
    client: str
    target: str
    status: Literal["ok", "skipped"]
    count: int = 0
    reason: str | None = None


@dataclass
class RunContext:
    """What every reader of a run shares.

    `upcoming_end` maps a client name to the end of its look-ahead window (`collect.py run` always sets
    it; it is None only for a context built directly, as in tests); the calendar readers also read
    events from `now` to there. `sign_in` is the `collect.py run --sign-in` choice: None (off), `"all"`
    (every Graph mailbox without a token cache), or a frozenset of mailbox names.
    """

    run_dir: Path
    deep: bool
    now: datetime
    upcoming_end: dict[str, datetime] | None = None
    sign_in: frozenset[str] | str | None = None


Reader = Callable[[dict, str, dict, Period, RunContext], Iterable[tuple[str, list[Item]]]]

# `probe(cfg, client, client_cfg)`: what `config.py check` runs for a configured source. One state per
# target (count 0), reading no data and signing in nowhere; `ok` means ready.
Probe = Callable[[dict, str, dict], list[SourceState]]


def unexpected_reason(exc: BaseException) -> str:
    """`error: <Type>: <message>` on one line, for a reader failure nobody planned for."""
    return "error: " + one_line(f"{type(exc).__name__}: {exc}")


def state_line(state: SourceState) -> str:
    """`<status> <source> <client> [<target>] <count> items | - <reason>`, as collect and check print it."""
    parts = [state.status, state.source, state.client]
    if state.target:
        parts.append(state.target)
    if state.status == "ok":
        parts.append(f"{state.count} items")
    else:
        parts.append(f"- {state.reason}")
    return " ".join(parts)


class TargetIterator:
    """Runs one job per target. A job that raises TargetUnavailable does not end the iteration."""

    def __init__(self, jobs: Iterable[tuple[str, Callable[[], list[Item]]]]):
        self._jobs: Iterator[tuple[str, Callable[[], list[Item]]]] = iter(jobs)

    def __iter__(self) -> "TargetIterator":
        return self

    def __next__(self) -> tuple[str, list[Item]]:
        target, job = next(self._jobs)
        try:
            return target, job()
        except TargetUnavailable:
            raise
        except Exception as exc:  # an unexpected bug in one target must not end the others
            raise TargetUnavailable(target, unexpected_reason(exc)) from exc
