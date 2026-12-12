"""The source readers, registered by name.

READERS and CONFIGURED keep the fixed order below; a name that is not implemented yet is absent.
A source's `configured(client_cfg)` says whether the client has anything to read for it: when it
does not, collect records one "not configured" state and never calls the reader.
"""

from typing import Callable

from ws.sources.base import Reader
from ws.sources.git import collect_git
from ws.sources.git import configured as git_configured

ORDER = ("git", "github", "bitbucket", "outlook-desktop", "graph", "transcripts")

_AVAILABLE: dict[str, tuple[Reader, Callable[[dict], bool]]] = {
    "git": (collect_git, git_configured),
}

READERS: dict[str, Reader] = {name: _AVAILABLE[name][0] for name in ORDER if name in _AVAILABLE}
CONFIGURED: dict[str, Callable[[dict], bool]] = {
    name: _AVAILABLE[name][1] for name in ORDER if name in _AVAILABLE
}
