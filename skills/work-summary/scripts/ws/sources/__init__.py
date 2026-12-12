"""The source readers, registered by name.

READERS, CONFIGURED, and PROBES keep the fixed order below. A source's `configured(client_cfg)` says
whether the client has anything to read for it: when it does not, collect records one "not configured"
state and never calls the reader; `config.py check` does the same and never calls the probe.
"""

from typing import Callable

from ws.sources.base import Probe, Reader
from ws.sources.bitbucket import collect_bitbucket
from ws.sources.bitbucket import configured as bitbucket_configured
from ws.sources.bitbucket import probe as bitbucket_probe
from ws.sources.git import collect_git
from ws.sources.git import configured as git_configured
from ws.sources.git import probe as git_probe
from ws.sources.github import collect_github
from ws.sources.github import configured as github_configured
from ws.sources.github import probe as github_probe
from ws.sources.graph import collect_graph
from ws.sources.graph import configured as graph_configured
from ws.sources.graph import probe as graph_probe
from ws.sources.outlook_com import collect_outlook_desktop
from ws.sources.outlook_com import configured as outlook_desktop_configured
from ws.sources.outlook_com import probe as outlook_desktop_probe
from ws.sources.transcripts import collect_transcripts
from ws.sources.transcripts import configured as transcripts_configured
from ws.sources.transcripts import probe as transcripts_probe

ORDER = ("git", "github", "bitbucket", "outlook-desktop", "graph", "transcripts")

_AVAILABLE: dict[str, tuple[Reader, Callable[[dict], bool], Probe]] = {
    "git": (collect_git, git_configured, git_probe),
    "github": (collect_github, github_configured, github_probe),
    "bitbucket": (collect_bitbucket, bitbucket_configured, bitbucket_probe),
    "outlook-desktop": (collect_outlook_desktop, outlook_desktop_configured, outlook_desktop_probe),
    "graph": (collect_graph, graph_configured, graph_probe),
    "transcripts": (collect_transcripts, transcripts_configured, transcripts_probe),
}

READERS: dict[str, Reader] = {name: _AVAILABLE[name][0] for name in ORDER if name in _AVAILABLE}
CONFIGURED: dict[str, Callable[[dict], bool]] = {
    name: _AVAILABLE[name][1] for name in ORDER if name in _AVAILABLE
}
PROBES: dict[str, Probe] = {name: _AVAILABLE[name][2] for name in ORDER if name in _AVAILABLE}
