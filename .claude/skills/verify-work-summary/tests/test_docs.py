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
_COMMAND = re.compile(
    r"<skill-dir>/scripts/([A-Za-z0-9_]+)\.py(?:[ \t]+([^\s]+)(?:[ \t]+([^\s]+))?)?"
)
_WORD = re.compile(r"[a-z][a-z-]*")
_TRIM = "`.,;:()\"'"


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


def help_of(script: str, *words: str) -> str:
    """The `--help` text of a script, or of one of its subcommands (`words`)."""
    key = (script, *words)
    if key not in _HELP:
        path = SCRIPTS / f"{script}.py"
        assert path.is_file(), f"{script}.py is not a script of the skill"
        result = subprocess.run(
            [sys.executable, str(path), *words, "--help"], capture_output=True, text=True, encoding="utf-8",
            env=os.environ.copy(), cwd=REPO,
        )
        assert result.returncode == 0, f"{script}.py {' '.join(words)} --help: {result.stderr}"
        _HELP[key] = result.stdout
    return _HELP[key]


def choices_of(help_text: str) -> set:
    """The subcommands an argparse help lists: `{a,b,c}` groups and the indented command list under
    `positional arguments:`. Text elsewhere in the help (the description) is not searched."""
    found: set = set()
    section = False
    for line in help_text.splitlines():
        if re.match(r"^[a-z][a-z ]*:\s*$", line):
            section = line.strip() == "positional arguments:"
            continue
        if not section:
            continue
        group = re.match(r"^\s+\{([^}]*)\}", line)
        if group:
            found.update(part.strip() for part in group.group(1).split(","))
            continue
        entry = re.match(r"^ {4}([a-z][a-z-]*)(?:\s|$)", line)
        if entry:
            found.add(entry.group(1))
    return found


def clean(token):
    """A command word from a doc token (`show`, `add.`), or None for an option or a placeholder."""
    if token is None or token.startswith("-"):
        return None
    word = token.strip(_TRIM)
    return word if _WORD.fullmatch(word) else None


def commands_in_docs() -> list:
    found = []
    for path in DOCS:
        for match in _COMMAND.finditer(text_of(path)):
            script, first, second = match.groups()
            command = clean(first)
            # A token that starts with `-` is an option, not a subcommand (`assign.py --run DIR`).
            nested = clean(second) if command else None
            found.append((path.name, script, command, nested))
    return found


def check_command(script: str, command, nested) -> str | None:
    """None when the command exists, else why not."""
    if command is None:
        return None if help_of(script) else "no help"
    if command not in choices_of(help_of(script)):
        return f"{script}.py has no subcommand {command!r}"
    inner = choices_of(help_of(script, command))
    if nested is not None and inner and nested not in inner:
        return f"{script}.py {command} has no subcommand {nested!r}"
    return None


def test_commands_found():
    assert len(commands_in_docs()) >= 20


@pytest.mark.parametrize("doc, script, command, nested", sorted(set(commands_in_docs()), key=str))
def test_commands_exist(doc, script, command, nested):
    problem = check_command(script, command, nested)
    assert problem is None, f"{doc}: {problem}"


def test_command_check_catches_mistakes():
    assert check_command("config", "client", "add") is None
    assert check_command("timesheet", "ledger", "show") is None
    assert check_command("auth", "bitbucket", "set-token") is None
    assert check_command("config", "clinet", None) is not None
    assert check_command("config", "client", "ad") is not None
    assert check_command("timesheet", "ledger", "shw") is not None
    assert clean("add.") == "add" and clean("`show`") == "show" and clean("--run") is None and clean("DIR") is None


def test_every_script_is_documented():
    documented = {script for _, script, _, _ in commands_in_docs()}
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


def test_report_sections_are_documented():
    """Every report section is named in reports.md, and the removed `next_steps` appears in the docs
    only inside the refusal message the scripts print."""
    from ws.report import NEXT_STEPS_REPLACED, SECTIONS

    text = text_of(SKILL / "references" / "reports.md")
    for name in SECTIONS["report"]:
        assert f"`{name}`" in text, f"section {name} is not documented in reports.md"
    for path in DOCS:
        left = text_of(path).replace(NEXT_STEPS_REPLACED, "")
        assert "next_steps" not in left, f"{path.name} still names the removed next_steps section"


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
