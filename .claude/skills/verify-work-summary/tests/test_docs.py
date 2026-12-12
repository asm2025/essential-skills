"""The skill's documentation: SKILL.md and the references agree with the scripts."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import REPO, SCRIPTS

SKILL = REPO / "skills" / "work-summary"
DOCS = [SKILL / "SKILL.md", *sorted((SKILL / "references").glob("*.md"))]
REFERENCES = ["config.md", "sources.md", "connectors.md", "reports.md", "admin-consent-request.md"]
TRIGGERS = [
    "summarize my work", "what did I do last week", "weekly report for my manager", "status report",
    "fill my timesheet", "timesheet", "standup notes", "configure work summary",
]
_COMMAND = re.compile(r"<skill-dir>/scripts/([A-Za-z0-9_]+)\.py(?:[ \t]+([^\s]+))?")
_WORD = re.compile(r"[a-z][a-z-]*")


def text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_files_exist():
    assert (SKILL / "SKILL.md").is_file()
    for name in REFERENCES:
        assert (SKILL / "references" / name).is_file(), name


def test_frontmatter():
    text = text_of(SKILL / "SKILL.md")
    match = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter"
    front = match.group(1)
    name = re.search(r"^name:\s*(\S+)\s*$", front, re.MULTILINE)
    assert name and name.group(1) == "work-summary"
    description = re.search(r"^description:\s*(.+)$", front, re.MULTILINE)
    assert description, "the frontmatter needs a description"
    lowered = description.group(1).lower()
    found = [t for t in TRIGGERS if t.lower() in lowered]
    assert len(found) >= 5, f"the description names only {found}"


def test_no_repo_root_paths():
    for path in DOCS:
        assert "skills/work-summary/" not in text_of(path), path.name
    assert "<skill-dir>/scripts/" in text_of(SKILL / "SKILL.md")


_HELP: dict = {}


def help_of(script: str) -> str:
    if script not in _HELP:
        path = SCRIPTS / f"{script}.py"
        assert path.is_file(), f"{script}.py is not a script of the skill"
        result = subprocess.run(
            [sys.executable, str(path), "--help"], capture_output=True, text=True, encoding="utf-8",
            env=os.environ.copy(), cwd=REPO,
        )
        assert result.returncode == 0, result.stderr
        _HELP[script] = result.stdout
    return _HELP[script]


def commands_in_docs() -> list:
    found = []
    for path in DOCS:
        for match in _COMMAND.finditer(text_of(path)):
            script, token = match.group(1), match.group(2)
            # A token that starts with `-` is an option, not a subcommand (`assign.py --run DIR`).
            command = token if token and _WORD.fullmatch(token) else None
            found.append((path.name, script, command))
    return found


def test_commands_found():
    assert len(commands_in_docs()) >= 20


@pytest.mark.parametrize("doc, script, command", sorted(set(commands_in_docs()), key=str))
def test_commands_exist(doc, script, command):
    listing = help_of(script)
    if command is not None:
        assert re.search(rf"(?<![\w-]){re.escape(command)}(?![\w-])", listing), (
            f"{doc}: {script}.py has no subcommand {command!r}"
        )


def test_every_script_is_documented():
    documented = {script for _, script, _ in commands_in_docs()}
    scripts = {p.stem for p in SCRIPTS.glob("*.py")}
    assert scripts <= documented, f"undocumented scripts: {sorted(scripts - documented)}"


def test_config_fields_documented():
    from ws.config import ENTITIES

    text = text_of(SKILL / "references" / "config.md")
    for entity in ENTITIES.values():
        assert f"`{entity.name}`" in text, f"entity {entity.name} is not documented"
        for field in entity.fields:
            assert f"`{field}`" in text, f"{entity.name}.{field} is not documented in config.md"


def test_sections_documented():
    from ws.report import SECTIONS

    text = text_of(SKILL / "references" / "reports.md")
    for names in SECTIONS.values():
        for name in names:
            assert f"`{name}`" in text, f"section {name} is not documented in reports.md"


def test_kinds_documented():
    from ws.items import FLAGS, KINDS

    text = text_of(SKILL / "references" / "connectors.md")
    for kind in KINDS:
        assert f"`{kind}`" in text, f"item kind {kind} is not in connectors.md"
    for flag in FLAGS:
        assert f"`{flag}`" in text, f"item flag {flag} is not in connectors.md"


_BRITISH = [
    r"colour", r"organis(e|ed|es|ing|ation)", r"behaviour", r"centre", r"licence",
    r"analys(e|ed|es|ing)\b", r"catalogue", r"\bgrey",
]


@pytest.mark.parametrize("pattern", _BRITISH)
def test_us_spelling(pattern):
    for path in DOCS:
        match = re.search(pattern, text_of(path), re.IGNORECASE)
        assert match is None, f"{path.name}: British spelling {match.group(0)!r}"
