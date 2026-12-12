"""The source readers, registered by name.

READERS and CONFIGURED keep the fixed order below; a name that is not implemented yet is absent.
A source's `configured(client_cfg)` says whether the client has anything to read for it: when it
does not, collect records one "not configured" state and never calls the reader.
"""

from typing import Callable

from ws.sources.base import Reader
from ws.sources.bitbucket import collect_bitbucket
from ws.sources.bitbucket import configured as bitbucket_configured
from ws.sources.git import collect_git
from ws.sources.git import configured as git_configured
from ws.sources.github import collect_github
from ws.sources.github import configured as github_configured
from ws.sources.graph import collect_graph
from ws.sources.graph import configured as graph_configured
from ws.sources.outlook_com import collect_outlook_desktop
from ws.sources.outlook_com import configured as outlook_desktop_configured
from ws.sources.transcripts import collect_transcripts
from ws.sources.transcripts import configured as transcripts_configured

ORDER = ("git", "github", "bitbucket", "outlook-desktop", "graph", "transcripts")

_AVAILABLE: dict[str, tuple[Reader, Callable[[dict], bool]]] = {
    "git": (collect_git, git_configured),
    "github": (collect_github, github_configured),
    "bitbucket": (collect_bitbucket, bitbucket_configured),
    "outlook-desktop": (collect_outlook_desktop, outlook_desktop_configured),
    "graph": (collect_graph, graph_configured),
    "transcripts": (collect_transcripts, transcripts_configured),
}

READERS: dict[str, Reader] = {name: _AVAILABLE[name][0] for name in ORDER if name in _AVAILABLE}
CONFIGURED: dict[str, Callable[[dict], bool]] = {
    name: _AVAILABLE[name][1] for name in ORDER if name in _AVAILABLE
}
