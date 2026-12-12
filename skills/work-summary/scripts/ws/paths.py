"""Where the skill keeps its files.

The config is $WORK_SUMMARY_CONFIG, else $WORK_SUMMARY_HOME/config.json, else
~/.work-summary/config.json. The ledger and the token caches live under the home folder.
"""

import os
from pathlib import Path


def home_dir() -> Path:
    env = os.environ.get("WORK_SUMMARY_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".work-summary"


def config_path() -> Path:
    env = os.environ.get("WORK_SUMMARY_CONFIG")
    if env:
        return Path(env).expanduser()
    return home_dir() / "config.json"


def ledger_dir() -> Path:
    return home_dir() / "ledger"


def tokens_dir() -> Path:
    return home_dir() / "tokens"
