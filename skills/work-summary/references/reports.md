# Reports reference

Three report types: a manager `report` (default), a `timesheet`, and a `standup`. You write each as a report file, `render.py` validates it and renders the chat answer or a file. Write the text only from `<run>/report-items.jsonl`: it is the filtered list, and it already leaves out the other clients' items and whatever a client's level excludes.

## Detail levels

An audience gives each client a level. The level is enforced in code twice: `assign.py` leaves the excluded items out of `report-items.jsonl`, and `render.py` refuses a report that goes beyond a client's level.

| Level | What the report has | `report-items.jsonl` holds |
|---|---|---|
| `full` | Every section | All of the client's items |
| `summary` | `highlights`, `progress`, and `focus` (a standup: `done` only), with no email or meeting detail | The client's items without the `email_sent`, `email_received`, `meeting`, `chat`, and `transcript` kinds |
| `hours` | Timesheet totals only: no sections, but a numeric `hours_total` | No items at all |

`for <client>` and `--combined` use `full`.

## Report sections

Each section is dropped when empty.

| Section | Heading | What goes in it |
|---|---|---|
| `highlights` | Highlights | What shipped or was finished. |
| `progress` | Progress | By project or repo, including the owner's Jira numbers (for example 3 of 5 planned issues done). |
| `meetings` | Meetings and decisions | Who was there and what was decided. |
| `blockers_and_risks` | Blockers and risks | From emails and meetings. Every entry has a `tag`: `blocker` or `risk`. |
| `requests` | Requests and notifications | Important or flagged mail and notifications that need no action from the owner. A request the owner must act on goes in `action_items` instead, never in both. |
| `action_items` | Action items | The owner's own tasks, one per line, with its due date when the source gives one. |
| `focus` | Focus for `<ahead_label>` | Two to five priorities for the period that follows the reported one, each tied to what this period left open or decided. |

The old "Next steps" section is gone. `render.py` refuses a report file that still uses it with `next_steps was replaced by action_items and focus`, and `config.py` refuses a saved target that names it with the same message (`references/config.md`).

The `focus` heading reads `Focus for <ahead_label>`, the label being the client's `ahead_label` in `<run>/run.json` (for example `the week of Dec 14`, `Mon Dec 14`, `January 2027`, `Dec 14 – Dec 20`). A run folder collected before the label existed, or with no `run.json`, gives the heading `Focus`.

### Where action items and focus come from

- **Action items:** the owner's own action items in the period's meetings and recaps (notetaker summaries list them by name); mail in the period that asks the owner for something and has no reply from the owner; open Jira issues assigned to the owner with a due date or sprint in the look-ahead window; open pull requests that wait on the owner's review (the items titled `Review requested: PR #<n>: <title>`); and the owner's own open pull requests that need a fix or a merge. Cite each line's items.
- **Focus:** start from what this period left open (open pull requests, issues in progress, decisions that start new work, blockers), then add the meetings ahead (the `upcoming` meetings) that shape the next period. Each line says what the priority is and why, citing the items it rests on.
- The items ahead (`upcoming` flag) are what the look-ahead window read: calendar events, open Jira issues nothing touched in the period, and open pull requests. They are never work done and never count hours.

### Focus at summary level

A `summary` client has no email, meeting, chat, or transcript items, so its `focus` can rest only on commits, pull requests, reviews, and Jira. `render.py` enforces one rule on it: every `focus` entry of a `summary` client must cite at least one item (from that client's own items, as for any entry), and an entry that cites none is refused, not just warned about. A `summary` client has no `action_items`.

`render.py` checks only that a summary focus entry cites an allowed item, not what the entry says. So a line that cites a pull request could still carry what a meeting said, and only you can prevent that: write each summary focus line from its cited items alone (their titles, details, and states), and never from a meeting, mail, chat, or transcript you read in the connector step. A summary focus line never mentions people, meetings, or mail. The audience learns the client's direction, not the content of its meetings.

The tags: `blocker` is something that stops the work now; `risk` is something that may take the work off track. A tag is allowed only in `blockers_and_risks`, and required there. Targets can use the two apart as `{blockers}` and `{risks}`.

Received mail counts no hours and is never work done: it feeds `requests` and `action_items`.

## Standup

Short lines, usually one client. Collect with `--period standup` so `done` covers the time since the client's last workday and `today` sees the rest of today's calendar (`--period standup` alone looks ahead to the end of today).

| Section | Heading | What goes in it |
|---|---|---|
| `done` | Done | Since the client's last workday. |
| `today` | Today | Today's calendar (the `upcoming` meetings) and open action items. |
| `blockers` | Blockers | From emails and meetings. |

The notetaker recap of the client's standup meeting is the default source. When `report-items.jsonl` holds a standup meeting in the period with a recap (a `meeting` whose `sources` or `source` names a notetaker such as `fathom`, usually titled "standup"), write `done` from what the recap says the owner did, decided, or presented; `today` from the owner's own action items in it, then today's calendar; and `blockers` from the blockers it names for the owner's work. Cite the meeting's item id on each line that rests on it. Then add commits, pull requests, Jira, and mail only for work the recap does not already cover. With no recap in the period (no notetaker connector, or no recorded standup), write the sections from the items as before. A `summary` client's standup has no meeting items, so the recap is not used there.

## The report file

JSON, written to `<run>/report.json` (or anywhere; `--report` takes the path):

```json
{
  "version": 1,
  "type": "report",
  "language": "English",
  "period": { "start": "2026-12-01", "end": "2026-12-07", "label": "Dec 1 - Dec 7, 2026" },
  "clients": [
    {
      "client": "woodgrove",
      "level": "full",
      "hours_total": 31.5,
      "sections": {
        "highlights": [
          { "text": "Fixed the agent name in the patch report (PMNV-33).", "items": ["git:woodgrove:portal:3f2a9c1d4e5b", "jira:PMNV-33"], "link": null }
        ],
        "blockers_and_risks": [
          { "text": "Waiting on the staging credentials from IT.", "items": ["outlook:woodgrove-mail:AAMk1"], "tag": "blocker" }
        ]
      }
    }
  ],
  "unassigned": []
}
```

- `version` is `1`. `type` is `report`, `standup`, or `timesheet`. `language` is optional and not empty when present.
- `period.start` and `period.end` are `YYYY-MM-DD` (the last day, inclusive), `label` is the text of the heading.
- `clients` lists each client of the selection once. `client` is its key, and `level` must equal the level in `selection.json` (`levels`). `hours_total` is a number or null, and required for an `hours` client in a report or standup. `sections` is an object; for a timesheet it is `{}`. Only the sections of the type, within the level, are allowed.
- An entry is `{ "text", "items", "link", "tag" }`: `text` is required and not empty (one bullet), `items` is the list of item ids it rests on (it may be empty for a line like an hours comparison, but `render.py` then prints a `WARNING:` on stderr for each such entry, naming its client, section, and first 60 characters, so cite items wherever the line rests on any), `link` is an optional URL (when null, the first linked item's link is used in `.xlsx` and `.csv` files); the Markdown and chat answer link only `http`, `https`, `mailto`, and `file` URLs and show the text alone for any other scheme, `tag` is `blocker` or `risk` in `blockers_and_risks` and absent elsewhere.
- An entry under a client may cite only that client's items. `unassigned` entries (a combined report only) may cite only items that have no client. `render.py` refuses anything else, an id missing from `report-items.jsonl`, a client outside the selection, a level that differs, and a section beyond the level, and lists every problem at once.
- An item with the `multi_client` flag involves more than one client's people (for example a notetaker recording merged into one client's meeting). Under a client, write only what concerns that client, and never name the other client, its people, or its issue keys. The notetaker summary may mention them: leave those parts out.
- The chat answer is `Sources:` (every skipped source is named), then a heading with the type and the period label, a `##` heading per client, a `###` heading per section, and one bullet per entry (a blocker or risk starts with its tag, a link follows in parentheses). An `hours` client shows `Hours: <total>`. `Unassigned` comes last in a combined report.

A timesheet report file is `{"version": 1, "type": "timesheet", "period": {...}, "clients": [{"client": "woodgrove", "level": "full", "sections": {}}]}`. Its rows are not in the file: `render.py` reads `timesheet.json`.

### Hours in a report

For an `hours` client, put its confirmed or estimated hours in `hours_total`. Take them from `timesheet.py estimate` (sum the client's rows) or `timesheet.py ledger show --client <c> --month YYYY-MM` (confirmed hours). To compare with last week, read last week's confirmed rows with `ledger show`, and write the comparison as one `progress` entry with no items ("31.5h, up from 28h last week"). Say so when the ledger has no confirmed hours for the previous period.

## Timesheet

Rows are per client, per day, per task. A task is a Jira issue when items share an issue key (`refs`), otherwise a repo (commits, pull requests, reviews), otherwise a meeting by its title. Sent emails with no issue key make one `Email` row per client per day. You write each task's description in the report if the owner wants one; the script's `task` text is the default.

Hours come from `timesheet.py estimate`, which reads `<run>/hours-items.jsonl` and `run.json`:

- **Jira worklogs** replace the estimate for their task that day. The basis says "Jira worklog".
- **Meetings:** the calendar event's start and end (accepted or organized, busy, timed, not canceled). A notetaker or transcript meeting with no calendar event uses the recording's length when it has an `end`. A meeting still in progress when the run was created counts only up to that moment.
- **Commits:** one work session while consecutive commits are less than `session_gap_minutes` apart, plus `session_lead_in_minutes` before the session's first commit. The lead-in stops at the local midnight of the first commit's day, so it never reaches back into the day before.
- **Sent emails:** `email_minutes` each, absorbed when they fall inside other work.
- Counted once: where intervals overlap, the minutes go to one task by priority: Jira worklog, then meeting, then commit session, then email. A meeting during a coding session keeps its full length and the session loses those minutes.
- A row is never dated outside the client's period (`clients.<name>.start` and `.end` in `run.json`). Every interval is clipped to the period first, so a meeting that crosses the period's edge counts only its part inside. A client with items in `hours-items.jsonl` must have a valid period in `run.json`, or `estimate` exits 1.
- The day's total is rounded to `round_to_hours`, each row too, and the rounding difference goes to the largest row so the rows add up to the day. Rows that round to 0 are dropped. A day over `long_day_hours` is flagged `long day`.
- Workdays with no activity get no row: such a day is leave, or work continued from the day before.
- Never counted: received mail, Teams chats, Jira issues, pull requests, reviews, events ahead of now (`upcoming`), items that start after the run was created, and items with no client.
- The `basis` says where the number came from: `meeting 45m`, `commits 10:05–12:40, estimated`, `Jira worklog 1h30m`, `emails 3×5m`.

The table has `#`, `date`, `client`, `task`, `proposed`, `final`, `basis`, and `flags`. A row marked `new` has activity that the ledger's confirmed row does not cover yet.

### Corrections

Show the proposal in chat and take corrections until the owner confirms. Map the phrases to calls:

| Owner says | Call |
|---|---|
| "Tue: 6h total" | `timesheet.py adjust --run <run> --day <that date> --total 6` (add `--client <c>` when several clients have rows that day). It spreads 6 hours over that day's rows in proportion to their proposed hours, rounded to the step. |
| "task 3 is 2h" | `timesheet.py adjust --run <run> --row 3 --hours 2` (the row number the table printed). |
| "drop row 4" | `timesheet.py adjust --run <run> --row 4 --hours 0`. A row at 0 hours is left out of every output (`timesheet.json`, chat, `.md`, `.xlsx`, `.csv`, and the day's `Total`) and stays at 0 in the ledger, so the next estimate reuses the 0. |
| "looks right" | `timesheet.py confirm --run <run>` |

Only `confirm` sets the unset `final_hours` to the proposal, writes the ledger (`<home>/ledger/<client>/<yyyy-mm>.json`, one entry per row with its proposed hours, final hours, basis, item ids, and the confirmation time), and writes `<run>/timesheet.json` (without the 0-hour rows). It needs `selection.json` (from `assign.py`) and each client's period in `run.json`; it exits 1 without the first, or when a client with rows has no valid period. Confirming a period again replaces that client's ledger rows for the period (the local days of its start to its end, in its time zone) with the confirmed rows, and prints `<client>: removed <n> ledger rows of <first>..<last> that this confirmation no longer has` when earlier rows are gone; rows outside the period stay. `estimate` and `adjust` print the same count before confirming (`<client>: confirming will remove <n> ledger rows of <first>..<last> that this estimate no longer has`; they write nothing to the ledger, and print nothing of this without `selection.json`): show that line with the table and confirm only after the owner accepts it. A source skipped in the run (Outlook closed, an expired sign-in) drops its rows, so when the previewed count is unexpected, run `collect.py` and `assign.py` again and `estimate` again before confirming. `estimate` and `adjust` remove an earlier `timesheet.json`, so confirm again before rendering. Estimating the same period again reuses the confirmed rows; rows with new activity are marked `new`. `timesheet.py ledger list [--client C]`, `ledger show --client C --month YYYY-MM`, and `ledger remove --client C (--all | --date D --task KEY --month M)` correct or clear entries; `remove` needs `--all` or at least one of `--date`, `--task`, `--month`.

### A timesheet for an audience

A `full` client's rows are shown as they are. A `summary` or `hours` client gets one row per day with the task `Total` and the day's summed final hours: meeting titles and email counts are the detail those levels exclude. A client outside the report is refused.

## Output

- Default: the answer in chat, with the sources at the top.
- A file only when the owner names one: `.md`, `.html`, `.xlsx`, or `.csv`, for any report type.
- Naming: a path such as `D:\out\ts.xlsx` writes `D:\out\20261212143005-ts.xlsx` (local time, `%Y%m%d%H%M%S`). A bare type (`md`, `html`, `xlsx`, `csv`) writes `<output_dir>/<timestamp>-<report>-<audience or client>.<ext>` (`combined` for a combined report), in `settings.output_dir` or the current folder. An existing file is never touched: a clash within the same second is an error.
- `--append <path>` and `--overwrite <path>` use the path exactly, with no timestamp. `--append` needs the file to exist.
- `.md`: the same text as the chat answer; `--append` adds a blank line and the text. A read-only `.md`, or one locked by another program, is an error (exit `1`) that leaves the file as it was.
- `.html`: the report as an email body for the owner to review, a complete UTF-8 HTML document in Calibri 11pt (inline styles, so Outlook keeps them). It has no `Sources:` line and no source states. Entry text comes from other people, so raw HTML and Markdown images in it are shown as text: no tag or `<img>` is made from it, and only `http`, `https`, and `mailto` links are made (a Markdown link to a drive path, a `//host/share`, or a relative path is shown as text). An entry's `link` is left out unless it is an `http`, `https`, or `mailto` link, so a transcript's `file:` path never reaches the email; the `.md` and chat keep it. After `OK: wrote <path>` it prints `SUBJECT: <subject>`, the default subject of the report's draft (below); a combined report, which gets no draft, gets no such line. Only `--overwrite` applies: `--append` and `--target` are a usage error (exit `2`, before the report is read). It needs `markdown-it-py`, `mdit-py-plugins`, and `linkify-it-py` (in `requirements.txt`); without them it exits `1` naming the package, and the other outputs are unaffected.
- Outlook draft (`render.py draft --run DIR --report FILE --html FILE [--mailbox NAME] [--to ADDRS] [--cc ADDRS] [--subject TEXT]`): the same email body as the `.html`, saved as a draft in classic Outlook on Windows (never sent). `--html` is the `.html` the owner reviewed: the draft is made only when its body equals the one built from the report file now, ignoring line endings, a leading UTF-8 BOM, and whitespace at the end of the file; any other difference exits `1` with `the report changed since <html path> was written; render the .html again and review it`, and an `--html` that cannot be read or is not UTF-8 exits `1` too. The draft is created in one account's own Drafts folder, with that account as the sender, in this order: `--mailbox` (a mailbox name, `outlook-desktop` backend, under any client), the audience's `draft_mailbox`, the one `outlook-desktop` mailbox address of the single client the selection covers (an audience's clients, or the client; the clients the report lists do not count, since a week may list fewer than the audience covers), else exit `2` with the candidates listed (never a guess). A combined report gets no draft (exit `2`). The subject is `--subject`, else `<Weekly report | Monthly report | Report | Standup | Timesheet>: <clients> — <period label>` (a report over two to seven days is Weekly, a whole calendar month or its month-to-date past the 7th is Monthly). The report goes above the account's signature. Prints `OK: saved a draft in <address> Drafts: <subject>`. Needs the packages `.html` needs; an account missing from Outlook, Outlook not classic or not on Windows, and an Outlook error each exit `1` with one `ERROR:` line.
- `.csv`: UTF-8 with a BOM, so Excel reads Arabic and other non-ASCII text (an append never adds a second BOM). No totals row. Bullet lines are written as `• ` (not `- `), and a cell that starts with `=`, `+`, `-`, `@`, a tab, or a carriage return gets a leading `'`, so a spreadsheet never runs it as a formula. `--append` needs the header to match the file's first row.
- `.xlsx`: one sheet per client, a `Summary` sheet first in a combined report, an `Unassigned` sheet when there are unassigned entries, and a totals row on timesheet sheets. `--append` adds rows to the matching sheet (created when missing) and adds no totals row to a timesheet sheet. Before `--append` or `--overwrite` changes an existing `.xlsx`, `render.py` copies it to `<name>.bak-<timestamp>.xlsx` and prints a `WARNING:` on stderr when it holds charts, images, pivot tables, or tables that `openpyxl` may not keep. The backup and that warning apply to `.xlsx` only. A workbook open in Excel, or read-only, is an error (exit `1`) that leaves the file as it was.
- Default layouts are flat rows. Reports and standups: `date, client, section, item, source, link` (the date is that of the entry's earliest item in the client's time zone, else the period's start). Timesheets: `date, client, project, task, proposed_hours, basis, final_hours`.
- `--target <name>` (a saved layout from `config.py target`) gives the target's columns instead, for an `.xlsx` or a `.csv`; `references/config.md` has the template fields. A target needs `.xlsx` or `.csv`, and a `.csv` needs `header_row` 1.
- `render.py chat`, `render.py file`, and `render.py draft` read `selection.json`, `report-items.jsonl`, and `sources.json` from the run folder (and `timesheet.json` for a timesheet). On success `render.py file` prints `OK: wrote <path>` and `render.py chat` prints the Markdown.
