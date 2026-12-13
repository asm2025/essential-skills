---
name: work-summary
description: Summarizes what the owner worked on for one or more clients, from git, GitHub, Bitbucket, Outlook and Teams, Jira, meeting notetakers, and transcript files, as a manager report, a timesheet with confirmed hours, or standup notes, in chat, as a .md, .html, .xlsx, or .csv file, or as a draft email in classic Outlook for the owner to review and send. Use for "summarize my work", "what did I do last week", "weekly report for my manager", "status report", "fill my timesheet", "timesheet", "standup notes", "action items", "next week's focus", "email draft", "Outlook draft", "draft the report as an email", and "configure work summary".
---

# work-summary

The owner works for several clients at once, each with its own mailbox, Jira, repos, and meetings. This skill collects the owner's activity for a period, keeps each client's data apart, and writes a report for the right audience. Python scripts read the local sources and do the filtering, hour arithmetic, and file writing; you read the connectors (Jira, Microsoft 365, notetakers), write the report text, and drive the scripts.

`<skill-dir>` is the folder holding this file. Run the scripts with `python` on Windows and `python3` on macOS and Linux. Every script exits `0` on success, `1` on a runtime error (the message is on stderr as `ERROR: ...`), and `2` on a usage error. A missing package fails at import with a Python traceback instead, which the Dependencies check below prevents. Read the message and fix the cause; never retry the same call unchanged.

References, loaded only when a step points at them:

- `references/config.md`: every config entity and field, with `config.py` examples.
- `references/sources.md`: what each source reads, when it is skipped, the mail rules, and Graph sign-in errors.
- `references/connectors.md`: how to read each connector and write its items.
- `references/reports.md`: report sections, detail levels, the timesheet rules, and the report file schema.
- `references/admin-consent-request.md`: an email template for a client's IT admin.

## Dependencies

Before the first run of a session, check the packages:

```bash
python -c "import openpyxl, msal, msal_extensions, keyring, docx, tzlocal, markdown_it, mdit_py_plugins, linkify_it"
```

On Windows also run `python -c "import win32com.client, tzdata"`. If an import fails, tell the owner which package is missing and ask before installing it, with the same interpreter that runs the scripts:

```bash
python -m pip install -r <skill-dir>/requirements.txt
```

If pip refuses with `externally-managed-environment`, ask whether to install with `--user` or into a virtual environment, and run the scripts with that environment's interpreter.

| Requirement | Purpose |
|---|---|
| Python 3.10 or newer | Runs the scripts |
| `openpyxl` | `.xlsx` output |
| `msal`, `msal-extensions` | Microsoft Graph sign-in and encrypted token cache (`requests` comes with `msal`) |
| `keyring` | Bitbucket API tokens in the OS keychain |
| `python-docx` | `.docx` transcript files |
| `tzlocal` | The machine's IANA time zone |
| `markdown-it-py`, `mdit-py-plugins`, `linkify-it-py` | Email HTML (`.html` output and Outlook drafts) |
| `tzdata` (Windows) | IANA zone names on Windows |
| `pywin32` (Windows) | Classic Outlook over COM |
| `git` | Required: reads commits |
| `gh` | Optional: GitHub pull requests and reviews |

## Calling the skill

Plain words are read by you; most options exist as flags on the scripts.

```
/work-summary
/work-summary report last week for fabrikam-manager
/work-summary timesheet last week for woodgrove to D:\out\ts.xlsx
/work-summary report --from 2026-12-01 --to 2026-12-10 --combined
/work-summary report last week for woodgrove-manager into woodgrove-weekly-notes --append D:\out\tracker.xlsx
/work-summary report last week for fabrikam-manager as an email draft
/work-summary standup
/work-summary configure
/work-summary configure check
```

- **Report type:** `report` (default), `timesheet`, or `standup`.
- **Period:** `today`, `yesterday`, `this week`, `last week`, `this month`, `last month`, or `--from YYYY-MM-DD --to YYYY-MM-DD` (inclusive). The default is this week, or the standup period for a standup.
- **Who it is for:** `for <audience>` (that audience's clients, each at its detail level), `for <client>` or `--client <client>` (that client alone, at full detail), or `--combined` (every client plus Unassigned, for the owner only). With none given: the only client when just one is configured; otherwise ask, listing the audiences (`config.py audience list`), the clients (`config.py client list`), and the combined view.
- **Output:** chat by default. A file only when the owner names one: a path such as `D:\out\ts.xlsx`, or a bare type (`md`, `html`, `xlsx`, `csv`). An email draft in classic Outlook (Windows) when the owner asks for an email, a draft, or an Outlook version: see "Email draft" in step 7. `into <target>` picks a saved layout (`config.py target list`). `--append` takes the exact path of an existing file; `--overwrite` takes the exact path of a file to replace (it also creates one that is missing).
- **Other options:** `--deep` reads full meeting transcripts; `--language <name>` is not a script flag: you write the report text in that language (default English; names, issue keys, and quotes stay as written) and set `"language"` in the report file.

## Workflow

### 1  Load the config

```bash
python <skill-dir>/scripts/config.py show
```

`ERROR: no config at ...; run config.py init` means none exists: offer to configure (the Configure section below). A config with no clients cannot be collected: `config.py client add` first. `config.py show` never prints secrets.

### 2  Work out the request

Decide the report type, the period, who it is for, and the output, as in "Calling the skill". Ask when no client or audience is given and several exist. For an audience, `config.py audience show <name>` lists its clients and their levels. Name the clients the run needs: an audience's clients (an `hours` client too, since its hours come from the same run), one client, or all of them for `--combined`.

### 3  Collect the local sources

```bash
python <skill-dir>/scripts/collect.py run --period last-week --clients woodgrove,fabrikam
```

- `--period` is one of `today`, `yesterday`, `this-week` (default), `last-week`, `this-month`, `last-month`, `standup`; `--from YYYY-MM-DD --to YYYY-MM-DD` replaces it.
- Every run looks ahead, whatever the period: it reads the calendar from now to the end of the period that follows the reported one (a weekly report sees next week, a monthly one next month, a standup the rest of today), and the readers add the open pull requests waiting on the owner. The window and its label are in `run.json` per client (`upcoming_end`, `ahead_label`; `references/sources.md` has the table). `--upcoming-days N` overrides the window with the next N workdays (0: the end of today); a report or standup needs no flag.
- Use `--period standup` for a standup (since each client's last workday; "Today" sees the calendar to the end of today). Always read the notetaker connectors for a standup (step 4): the recap of the client's last standup meeting is the default source for the notes (`references/reports.md`). Items ahead (the calendar events, open pull requests, and open Jira issues nothing in the period touched) feed a report's "Action items" and "Focus". Calendar events ahead carry the `upcoming` flag and never count hours (`collect.py` sets it on every reader meeting that starts after the run began, even when `--to` reaches today or later, and `assign.py` does the same for connector items, so a meeting that has not happened is never merged with one that has).
- `--deep` lets readers do fuller reads (full Teams transcripts, full transcript files). `--sources git,graph` limits the sources. `--run DIR` picks the run folder, which must be new or empty: a folder with anything in it is refused. Never reuse a run folder; leave `--run` out unless the owner names a place, and clean up the old one first.

It prints `RUN=<dir>` (the run folder: it holds email and meeting content) and one state line per source, client, and target: `ok git woodgrove portal 12 items`, or `skipped graph woodgrove woodgrove-graph - not signed in; run auth.py login woodgrove-graph`. A skipped source is never an error: the run goes on, and the answer names it (an unexpected reader failure is also a skipped state, `- error: <Type>: <message>`). A Graph mailbox that is not signed in is the owner's to fix: see "Signing in" below. `--sign-in [MAILBOX,...]` signs in to Graph mailboxes that have no token cache on this machine, during the run and in memory only (no value: all of them); ask the owner first.

### 4  Read the connectors

Query the connectors the session has, for the same period, and write their results as items into `<run>/items-connector-<name>.jsonl`, only for the run's clients (those in `run.json`). Per connector, `references/connectors.md` gives the tools, the query, the mapping to item fields, and the `collect.py note` call that records the state. Every connector source the session lacks is recorded as skipped:

```bash
python <skill-dir>/scripts/collect.py note --run <run> --source jira --client woodgrove --status skipped --reason "Atlassian connector not in this session"
```

### 5  Assign clients and filter

```bash
python <skill-dir>/scripts/assign.py --run <run> --audience fabrikam-manager
```

Use `--client <name>` or `--combined` instead of `--audience`. This is the privacy gate: it assigns each item without a client in this order, then keeps only the selected clients' items.

1. The reader's own client, then `rules` (first match wins: meeting title, email subject, attendee, or repo path pattern).
2. Attendee and sender domains against each client's `domains`: all domains of one client place the item there; domains of two or more clients leave it Unassigned with the `multi_client` flag.
3. Duplicate meetings merge: a notetaker recording with no client joins the one client whose calendar meeting it matches, even when its people include two clients.
4. `settings.default_client`, when set, takes what is still unassigned, except a `multi_client` item and any recording linked to one.
5. A second merge pass joins what the default client took with matching meetings; it never pulls a `multi_client` item or a recording linked to one into a client.
6. Otherwise the item stays Unassigned.

It writes `report-items.jsonl`, `hours-items.jsonl`, `unassigned.jsonl`, and `selection.json`. It needs the run folder (`run.json` must exist). It deletes its previous outputs, and the `timesheet-proposed.json` and `timesheet.json` derived from them, at the start of each run (so estimate and confirm again after it), so run it again after changing a rule or adding items. It prints the counts, `dropped_other_clients` (items of clients outside the selection), and `duplicate_ids` (repeated ids it dropped).

### 6  For a timesheet: estimate, confirm, finalize

```bash
python <skill-dir>/scripts/timesheet.py estimate --run <run>
```

Show the numbered table the script prints (proposed hours, basis, and the `new` and `long day` flags). `estimate` exits 1 when a client with items in `hours-items.jsonl` has no valid period in `run.json`. Take the owner's corrections, applying each with `timesheet.py adjust` (`--day D [--client C] --total H` or `--row N --hours H`); `references/reports.md` lists the phrases.

`estimate` and `adjust` also print, for each client, `<client>: confirming will remove <n> ledger rows of <first>..<last> that this estimate no longer has` when the ledger holds confirmed rows of the period that this estimate lacks (they write nothing to the ledger). Show the owner that line with the table. A source skipped in this run (Outlook closed, an expired sign-in) drops its rows, so when the count is unexpected, run `collect.py` and `assign.py` again, then `estimate`, before going on. Only when the owner confirms the table and accepts any such line:

```bash
python <skill-dir>/scripts/timesheet.py confirm --run <run>
```

This replaces each selected client's period in the ledger with the confirmed rows and writes `timesheet.json` without the rows set to 0. Nothing is final, and no file is produced, before it. `estimate` and `adjust` delete an earlier `timesheet.json`, so confirm again before rendering. `confirm` needs the `selection.json` that `assign.py` wrote and exits 1 without it, or when a client with rows has no valid period in `run.json`. It prints `<client>: removed <n> ledger rows ...` for what it removed; the count equals the one `estimate` previewed.

For an `hours` client in a report or standup, and for a report that compares hours with last week, take the totals from `timesheet.py estimate` (the rows of that client) or `timesheet.py ledger show --client <c> --month YYYY-MM` (confirmed hours), and put the number in the client's `hours_total` in the report file. `timesheet.py ledger list` shows which months hold confirmed hours.

### 7  Write the report, show it, write the file

Write the report file (`<run>/report.json`, the schema is in `references/reports.md`) **only from `<run>/report-items.jsonl`**. Never write from `items-*.jsonl`, `hours-items.jsonl`, or anything the scripts did not filter. An entry under a client cites only that client's item ids; an unassigned entry (combined reports only) cites only items with no client. `render.py` validates the file and refuses it, listing every problem, when an entry cites an id outside `report-items.jsonl`, names a client outside the selection, or goes beyond a client's level. Fix the report file and run it again. An entry with no item ids is not refused (except a `summary` client's `focus` entry, below) but is listed in a `WARNING:` on stderr (client, section, first 60 characters): relay those warnings, and cite items wherever a line rests on any.

A manager report has `action_items` (the owner's own tasks) and `focus` (the priorities for the period that follows, headed `Focus for <ahead_label>`) where it once had a single "Next steps" section; `render.py` refuses a report file that still uses the old section, and `config.py` refuses a target that names it, both with `next_steps was replaced by action_items and focus`. A `summary` client's `focus` entry must cite at least one item or `render.py` refuses it, and you write it from its cited items alone, never from a meeting, mail, chat, or transcript (`references/reports.md`, "Where action items and focus come from").

```bash
python <skill-dir>/scripts/render.py chat --run <run> --report <run>/report.json
```

Show its output as the answer: the `Sources:` line first (it names every skipped source), then the report. When the owner named a file:

```bash
python <skill-dir>/scripts/render.py file --run <run> --report <run>/report.json --out "D:\out\ts.xlsx"
```

Add `--append` (the file must exist) or `--overwrite` (the file is replaced, or created when missing); the path is used exactly, with no timestamp. Add `--target <name>` for a saved layout. An `.html` output (`--out "D:\out\weekly.html"` or `--out html`) is the report as an email body for the owner to review: it has no `Sources:` line, raw HTML and images in entries are shown as text, and an entry's link is kept only when it is `http`, `https`, or `mailto` (a transcript's `file:` path is left out). It takes `--overwrite` only: `--append` and `--target` with it are a usage error (exit `2`). Without `markdown-it-py`, `mdit-py-plugins`, and `linkify-it-py` installed it exits `1` naming the missing package; `chat`, `.md`, `.xlsx`, and `.csv` need none of them. Quote Windows paths in shell commands (`"D:\out\ts.xlsx"`): an unquoted backslash is dropped by bash. Relay the `OK: wrote <path>` line and any `WARNING:` line (an `.xlsx` that holds charts, images, pivot tables, or tables). After writing an `.html` for one audience or client, it also prints `SUBJECT: <subject>`, the default subject of its email draft. Without `--append` or `--overwrite`, a path gets a timestamp prefix and an existing file is never touched.

#### Email draft

When the owner asks for the report as an email, a draft, or an Outlook version:

1. Write the report file as usual (it must be for one audience or client; a combined report gets no draft).
2. Render the `.html` with `render.py file ... --out html`, or to the owner's path when they name one (add `--overwrite` there, so the path has no timestamp and a later render replaces the same file). Give the owner the full path from the `OK: wrote <path>` line; on Windows, offer to open it in the default browser (`start "" "<path>"` in cmd, `Invoke-Item "<path>"` in PowerShell). The owner reviews it. Changes go into the report file, and the `.html` is rendered again (with `--out html` each render is a new timestamped file: the newest is the one under review).
3. Only when the owner approves, ask for To and CC, and show the default subject (the `SUBJECT:` line of the render in step 2) in case they want another. Never invent or guess an address: use only what the owner gives. Both may stay empty for the owner to fill in Outlook.
4. Run `render.py draft`, with `--html` naming the reviewed file. On the report-changed error, render the `.html` again and go back to step 2. When it exits `2` and lists candidate mailboxes, show them to the owner, ask which account to send from, and run it again with `--mailbox <name>`. When it exits `2` with `no classic Outlook mailbox in the config; add one with config.py mailbox add`, the config has no mailbox a draft can use: offer to add one (`references/config.md`, `config.py mailbox add`), then run it again.
5. Tell the owner the draft is open on screen and saved in that account's Drafts folder, with their signature below the report, and that nothing was sent. A second run saves a second draft and leaves the first: tell the owner to delete a draft they no longer want.

```bash
python <skill-dir>/scripts/render.py draft --run <run> --report <run>/report.json --html "D:\out\weekly.html" --to "a@x.com, b@y.com" --cc "c@z.com"
```

`--html` is the file the owner reviewed. The draft is made only while it still matches the report file; otherwise it exits `1` with `the report changed since <html> was written; render the .html again and review it` (handled in step 4); it also exits `1` when `--html` cannot be read or is not UTF-8 (render it again). (An editor's saved copy that differs only in line endings, a leading BOM, or whitespace at the end still matches.) `--to` and `--cc` take addresses separated by commas or semicolons (empty entries and repeats are dropped; a malformed one exits `2`); `--subject` replaces the default `<Weekly report | Monthly report | Report | Standup | Timesheet>: <clients> — <period label>`. The draft goes in the Drafts folder of one classic Outlook account (Windows only), chosen in this order: `--mailbox <name>` (a mailbox name from the config, `outlook-desktop` backend, under any client), the audience's `draft_mailbox`, the single `outlook-desktop` mailbox address of the one client the selection covers (the audience's clients, or the client; a report that lists fewer clients than the audience covers does not count); with none of these it exits `2`: with several candidates it lists them, and with none in the config it says to add one (step 4 above). Never guess one. A combined report gets no draft (exit `2`). The draft opens on screen with the account's signature below the report; the owner reads it and sends it from Outlook. `render.py` never sends. Relay the `OK: saved a draft in <address> Drafts: <subject>` line. Exit `1` also covers Outlook missing (not Windows, or not classic Outlook), the account not in Outlook (`add <address> to classic Outlook`), and an Outlook error, each as one `ERROR:` line. It needs the same three packages as `.html`.

### 8  Unassigned, then clean up

Read `unassigned` in `selection.json`. For a per-client or audience run those items never appear in the report: tell the owner how many were left in Unassigned, and offer a rule that would place them, for example:

```bash
python <skill-dir>/scripts/config.py rule add heywoodgrove-sync --set 'match={"meeting_title":"HeyWoodgrove sync"}' --set client=woodgrove
```

In a combined run they appear as their own `Unassigned` section. After a new rule, run step 5 again.

Finish by deleting the run folder, which holds email and meeting content. `cleanup` refuses a folder that holds any file the run did not make, and deletes nothing then. That includes a report written under any name other than `report.json`, so always write the report file as `<run>/report.json`:

```bash
python <skill-dir>/scripts/collect.py cleanup --run <run>
```

## Signing in

`auth.py login <mailbox>` opens a browser window that the owner must finish. Ask first, and tell the owner to complete the sign-in there before you run it; never run it unattended.

```bash
python <skill-dir>/scripts/auth.py login woodgrove-graph
python <skill-dir>/scripts/auth.py status
```

Add `--device-code` when no browser can open. A skipped line `no token cache on this machine; collect with --sign-in, ...` means the machine has no encrypted token store (and `allow_plaintext_token_cache` is off): `auth.py login` cannot keep a sign-in there. Ask the owner, tell them to finish the sign-in in the browser window (or with the device code shown on stderr), and run `collect.py run ... --sign-in` (add the mailbox names to limit it, and `config.py mailbox folders <name> --sign-in` to list folders). The token is held in memory for that run only, so the next run asks again. Do not suggest turning on the plaintext cache unless the owner asks for persistence. A Bitbucket API token is never an argument: ask the owner to run `auth.py bitbucket set-token <workspace>` in their own terminal (it prompts for the token), so the token never passes through the chat. `auth.py logout <mailbox>` and `auth.py bitbucket remove-token <workspace>` remove them. Consent and sign-in errors are in `references/sources.md`, and the admin email template is `references/admin-consent-request.md`.

## Configure

`/work-summary configure` is an interview. Ask one thing at a time and turn each answer into a `config.py` call (`references/config.md` has the examples): add a client (it prints the time zone it stored, with a `WARNING:` when the machine's zone could not be found: confirm it with the owner), then its domains, time zone, work week, repos (the root folder of each repo), author emails, mailboxes and their folders (`config.py mailbox folders <name>` lists the folders to choose from), Jira sites, Bitbucket workspaces, and transcript folders; then audiences (for each one, ask "Which account should drafts for this audience come from?" and set `draft_mailbox` to one of the `outlook-desktop` mailboxes, whichever client it is under; skip it when the owner has no preference), targets, and rules. End with:

```bash
python <skill-dir>/scripts/config.py check
```

`check` prints one line per source and client in the same format as `collect.py run`, then a count of ready, skipped, and not configured. It reads no data and never signs in, but it may start classic Outlook. Add the connector sources yourself, since only you can see which connectors the session has. For `/work-summary configure check`, run only `check`.

## Rules that matter

- The client filter runs in code. Never put one client's item into another client's section, and never guess a client for an unassigned item.
- An item flagged `multi_client` involves several clients' people. Report only what concerns the client whose section it is in, and never name the other client, its people, or its keys.
- A report states every skipped source: keep the `Sources:` line at the top of the answer.
- The skill reads sources and never writes to them (no logging time to Jira).
- Never print or store a token, and never put a secret in the config.
