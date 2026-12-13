---
name: verify-work-summary
description: Prove that the work-summary skill's scripts work by running its pytest suite in a throwaway venv, with the OS keychain replaced by a file-backed fake. Use after changing anything under skills/work-summary/ (scripts, the ws package, SKILL.md, references), when a config field, source, or output format is added or changed, or when asked to verify or smoke-test the work-summary skill.
---

# Verify work-summary

The thing under test is the scripts in `skills/work-summary/scripts/` and the `ws` package behind them, run the way an agent runs them while following `skills/work-summary/SKILL.md`: through their command lines, as subprocesses. Pure conversion code (the Outlook, Graph, Bitbucket, and GitHub readers) is fed recorded samples, because the real accounts are not available here; see "What is not proved".

Harness: `.claude/skills/verify-work-summary/scripts/vws.py` (called `vws` below). Run every command from the repo root in Git Bash or another POSIX shell. The suite is pytest, in `.claude/skills/verify-work-summary/tests/`.

## Safety

Tests never touch the real keychain, the real config, a real mailbox, or the network:

- Each test gets its own `WORK_SUMMARY_HOME` in a temp folder, so the owner's `~/.work-summary/` is never read or written.
- An autouse fixture swaps the OS keychain for a file-backed fake (`tests/fakekeyring.py`, selected through `PYTHON_KEYRING_BACKEND`, which also reaches scripts run as subprocesses).
- Git repos, transcript folders, and workbooks are built under pytest's `tmp_path`. Never write test inputs or outputs inside the repo.

## Setup

```bash
VWS=.claude/skills/verify-work-summary/scripts/vws.py
eval "$(python "$VWS" setup | sed 's/^/export /')"   # sets PY and ROOT
```

`setup` creates `<tempdir>/verify-work-summary/venv` once (the packages in `skills/work-summary/requirements.txt` plus `pytest`) and prints `PY=<venv python>` and `ROOT=<folder>`. Use `"$PY"` for everything after it: the system Python lacks the skill's packages. `git` must be on the `PATH`.

## Test

Run only the test files for the area you changed, plus the files of code that consumes it and any guard test that scans the changed files:

```bash
"$PY" -m pytest .claude/skills/verify-work-summary/tests/test_assign.py -q
```

The tests build real git repositories through `tests/gitrepo.py`, and `conftest.py` points git at an empty global config so the machine's own git settings never reach a test. Check that the output lists only the files you meant. Do not run the whole suite after every change. Run it once when finishing a branch, if the change touched many areas:

```bash
"$PY" -m pytest .claude/skills/verify-work-summary/tests -q
```

| Changed | Run |
|---|---|
| `scripts/config.py`, `ws/config.py` | `test_config.py`, `test_check.py`, `test_docs.py`, `test_report_email.py` (`iter_mailboxes`) |
| `scripts/collect.py`, `ws/runfolder.py` (run-folder file names) | `test_collect.py`, `test_assign.py`, `test_timesheet_cli.py`, `test_period.py`, `test_e2e.py` |
| `ws/period.py` (periods, time zones, daylight saving) | `test_period.py`, `test_collect.py` |
| `ws/items.py` (the item schema) | `test_items.py`, `test_docs.py`, then every reader file below |
| `ws/sources/git.py` | `test_git.py` |
| GitHub reader (`ws/remotes.py`, `ws/sources/github.py`) | `test_github.py`, `test_bitbucket.py` |
| Bitbucket reader | `test_bitbucket.py`, `test_auth_tokens.py` |
| Outlook COM reader, `ws/mail.py` | `test_outlook_com.py`, `test_mail.py`, `test_graph.py`, `test_check.py`, `test_draft.py` (drafts use its `open_namespace`, `find_account`, and `com_errors`) |
| Graph reader, `ws/graph_auth.py`, `ws/graph_client.py`, `scripts/auth.py` | `test_graph.py`, `test_graph_auth.py`, `test_auth_tokens.py` |
| Transcript reader, `ws/transcript_text.py` | `test_transcripts.py`, `test_graph.py` |
| `ws/upcoming.py` (items ahead of the run) | `test_collect.py`, `test_assign.py`, `test_hours.py` |
| `scripts/assign.py`, `ws/assign.py` (client assignment, rules, audience filter) | `test_assign.py`, `test_e2e.py` |
| `scripts/timesheet.py`, `ws/hours.py`, `ws/ledger.py` | `test_hours.py`, `test_ledger.py`, `test_timesheet_cli.py` |
| `scripts/render.py`, `ws/report.py`, `ws/render_md.py`, `ws/entries.py` | `test_report.py`, `test_render_cli.py`, `test_render_md.py`, `test_config.py`, `test_targets.py`, `test_e2e.py` |
| `ws/report_email.py`, `ws/draft.py`, `ws/mdhtml.py` (the `.html` output and Outlook drafts) | `test_report_email.py`, `test_draft.py`, `test_mdhtml.py`, `test_render_cli.py`, `test_report.py` (no other client's item reaches the `.html` or the draft; helpers in `rendertools.py`) |
| `ws/fsutil.py` (atomic writes) | `test_fsutil.py`, `test_config.py`, `test_items.py`, `test_ledger.py`, `test_timesheet_cli.py`, `test_render_cli.py`, `test_render_table.py`, `test_assign.py` |
| Output files, targets, backups (`ws/output.py`, `ws/render_table.py`, `ws/targets.py`, `ws/entries.py`) | `test_output.py`, `test_targets.py`, `test_render_table.py`, `test_fsutil.py` |
| `ws/templates.py` (the template tokenizer shared by targets and config) | `test_targets.py`, `test_config.py` |
| `ws/times.py` (time parsing and normalization) | `test_github.py`, then the reader files that use it: `test_bitbucket.py`, `test_graph.py`, `test_hours.py`, `test_assign.py`, `test_render_table.py`, `test_timesheet_cli.py` |
| `ws/sources/text.py` (shared reader text helpers) | `test_bitbucket.py`, `test_github.py`, `test_graph.py` |
| `ws/sources/base.py` (reader framework) | `test_git.py`, `test_transcripts.py`, `test_outlook_com.py`, `test_graph.py`, `test_github.py`, `test_bitbucket.py`, `test_check.py`, `test_collect.py` |
| `ws/keychain.py` | `test_auth_tokens.py`, `test_bitbucket.py`, `test_check.py` |
| `ws/paths.py` (config, ledger, and token paths) | `test_config.py`, `test_ledger.py`, `test_timesheet_cli.py`, `test_graph_auth.py` |
| `ws/cli.py` (`UsageError`, `RuntimeFailure`, `run_main`) | every script's tests: `test_config.py`, `test_collect.py`, `test_assign.py`, `test_timesheet_cli.py`, `test_render_cli.py`, `test_auth_tokens.py` |
| `SKILL.md`, `references/*.md`, `requirements.txt` | `test_docs.py` |
| Anything that crosses scripts | `test_e2e.py` |

## What the suite proves

- **Client assignment and the privacy gate.** Reader client, then `rules`, then domains; then duplicate meetings merge (an unassigned recording joins the one client whose meeting it matches); then `settings.default_client` takes what is still unassigned, except a `multi_client` item and any recording linked to one; then a second merge pass that never pulls a `multi_client` item into a client; case and display-name variants of addresses; the multi-client case; the audience filter leaves no other client's item in `report-items.jsonl` or `hours-items.jsonl` (`test_assign.py`, `test_e2e.py`).
- **Periods and time zones.** Week and month boundaries, a commit at 01:30 Cairo time counting for Monday in Toronto, last week across the 2026-11-01 daylight-saving change (`test_period.py`, `test_git.py`, `test_collect.py`).
- **Readers.** Odd repos (not a repo, no commits, spaces in the path, detached HEAD, one author with two emails), recorded Outlook, Graph, Bitbucket, and GitHub samples, localized reply prefixes, several Outlook accounts in one profile, transcript files (`.txt`, `.md`, `.vtt`, `.srt`, `.docx`).
- **Hours.** Priority walk over overlapping intervals, rounding, long-day flags, the ledger (confirm, reuse, `new` rows, remove) (`test_hours.py`, `test_ledger.py`, `test_timesheet_cli.py`).
- **Reports and output.** Report file validation (every problem listed), levels, chat output, `.md`, `.html`, `.xlsx`, and `.csv` files, the Outlook draft (a fake COM namespace: the right account's Drafts folder, the report above the signature, `Send` never called, the sender order, no other client's item in the body), timestamped names, `--append` and `--overwrite`, backups, locked and read-only workbooks, saved targets (`test_report.py`, `test_render_*.py`, `test_output.py`, `test_targets.py`).
- **The whole pipeline.** `test_e2e.py` builds two git repos and a transcript folder, configures two clients and two audiences, runs `collect.py`, writes connector items, runs `assign.py`, renders a report and a timesheet, checks that a report citing another client's meeting is refused, checks that the other audience's view holds nothing of the first client, and cleans up.
- **The docs.** Every command in `SKILL.md` and the references exists in the scripts, every config field, section, kind, and flag is documented, and the docs use US spelling (`test_docs.py`).

## What is not proved

The harness cannot reach the owner's real Outlook, tenants, tokens, repos, or connectors. Those are human checks: see `docs/plans/3. Work Summary-verification.md` and, for Graph and Bitbucket, `docs/plans/3. Work Summary-verification-deferred.md`.

## Evidence

Pytest's pass or fail output is the evidence. Report the files you ran and their result line. When a script changes, run the changed path's test file and at least one unchanged neighbor.

## Cleanup

```bash
python "$VWS" cleanup          # deletes <root>/runs and keeps the venv
python "$VWS" cleanup --venv   # also deletes the venv
```

Run folders from `collect.py` are removed by the tests themselves (`collect.py cleanup`).

Keep this skill in sync with the skill under test: a new script, source, or output format gets a test file here and a row in the table above in the same change.
