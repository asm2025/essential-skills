"""Exit-code and error handling shared by every script.

Exit 0 is success, 1 a runtime error (missing config, unreadable file, write failure),
2 a usage error. Errors go to stderr as `ERROR: <message>`.
"""

import argparse
import sys
from typing import Callable, Sequence


class UsageError(Exception):
    """The command line or a value on it is wrong (exit 2)."""


class RuntimeFailure(Exception):
    """The command was valid but could not be carried out (exit 1)."""


class ArgParser(argparse.ArgumentParser):
    """An ArgumentParser whose errors are UsageErrors, so they exit 2 as `ERROR: ...`."""

    def error(self, message):
        raise UsageError(message)


def run_main(fn: Callable[[list], int], argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        code = fn(args)
    except UsageError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except RuntimeFailure as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0 if code is None else int(code)
