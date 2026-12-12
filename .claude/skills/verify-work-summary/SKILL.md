---
name: verify-work-summary
description: Prove that the work-summary skill's scripts work by running its pytest suite in a throwaway venv, with the OS keychain replaced by a file-backed fake. Use after changing anything under skills/work-summary/ (scripts, the ws package, SKILL.md, references), when a config field, source, or output format is added or changed, or when asked to verify or smoke-test the work-summary skill.
---

# Verify work-summary

Tests never touch the real keychain, the real config, or the network. Each test gets its own `WORK_SUMMARY_HOME` and a file-backed fake keyring.

## Setup

```bash
python .claude/skills/verify-work-summary/scripts/vws.py setup
```

Prints `PY=<venv python>` and `ROOT=<folder>`. The venv lives in `<tempdir>/verify-work-summary/venv`, outside the repo.

## Test

Run only the test files for the area you changed (plus the files of code that consumes it):

```bash
"$PY" -m pytest .claude/skills/verify-work-summary/tests/test_config.py -q
```

## Cleanup

```bash
python .claude/skills/verify-work-summary/scripts/vws.py cleanup [--venv]
```

Task 14 of the plan replaces this file with the full verification recipe.
