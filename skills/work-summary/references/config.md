# Config reference

The config is one JSON file. Its place, first match wins: `$WORK_SUMMARY_CONFIG`, then `$WORK_SUMMARY_HOME/config.json`, then `~/.work-summary/config.json` (`%USERPROFILE%\.work-summary\config.json` on Windows). `WORK_SUMMARY_HOME` also moves the `ledger/` and `tokens/` folders. `config.py path` prints the file in use. No secret is ever stored in it: Bitbucket tokens live in the OS keychain and Graph tokens in an encrypted cache under `tokens/`.

Every write is validated before it is saved: a change that fails validation exits `1`, lists each problem, and leaves the file as it was. A `--set` value of the wrong type for an entity field (`--set teams=1`, where a bool is needed) is a usage error and exits `2`; a wrong value given to `settings set` fails validation and exits `1`. Missing fields are filled with the defaults below when the file is read. `collect.py`, `assign.py`, `timesheet.py`, `render.py`, `auth.py`, and `config.py check` validate the file whenever they load it: a hand edit with a mistake (an empty `work_week`, a `domains` that is a string) stops them with `ERROR:` and one line per problem, and exit `1`.

## How `config.py` is called

```
config.py init | show | path | check
config.py me set --set name=Alex
config.py settings set --set hours.email_minutes=10 --set default_client=woodgrove
config.py <entity> add KEY [--client C] [--set field=value ...] [--before RULE]
config.py <entity> list [--client C]
config.py <entity> show KEY [--client C]
config.py <entity> update KEY [--client C] --set field=value ...
config.py <entity> remove KEY [--client C]
config.py mailbox folders NAME [--sign-in]
```

- `init` creates the file and fails when it exists. `show` prints the whole config. `check` tests every local source (see `sources.md`).
- `--client C` is required for every action on the entities that belong to a client (`add`, `list`, `show`, `update`, `remove`), and refused for the others.
- A `--set` value is JSON when it parses (`true`, `10`, `null`, `["a","b"]`, `{"k":"v"}`) and a plain string otherwise. A list field also takes `a,b`. A map field also takes `k=v,k=v`. Quote JSON for the shell: `--set 'match={"meeting_title":"Sync"}'`.
- `update` replaces the whole value of each field it sets (a list is replaced, not extended). The entities `author-email`, `domain`, and `transcript-folder` are plain values with no fields: use `add` and `remove`.
- `list` prints the keys, `show` prints the entry as JSON.

## Top level

| Field | Type | Default | Notes |
|---|---|---|---|
| `version` | number | `1` | Must be `1`. |
| `me.name` | string or null | `null` | The owner's name, for `{me.name}` in targets. Set with `me set --set name=...`. |
| `settings.output_dir` | string or null | `null` | Where a bare output type (`to xlsx`) writes; null is the current folder. |
| `settings.default_client` | string or null | `null` | Gets items that no reader, rule, or domain placed and that no duplicate-meeting merge put with a client. Never an item whose people match two or more clients' domains, nor a recording of such a meeting or one linked to it through another recording: they stay Unassigned with `multi_client`. A recording with two clients' people still joins the one client whose meeting it matches, before the default applies; what the default client takes never pulls in a `multi_client` meeting or a recording linked to one. Must be a configured client. Null leaves them Unassigned. |
| `settings.allow_plaintext_token_cache` | bool | `false` | Lets a Graph sign-in be cached in a plain file when no OS-encrypted store exists. See `sources.md`. |
| `settings.hours.session_gap_minutes` | number | `120` | Commits closer than this are one work session. |
| `settings.hours.session_lead_in_minutes` | number | `30` | Time counted before a session's first commit. |
| `settings.hours.email_minutes` | number | `5` | Time counted per sent email. |
| `settings.hours.round_to_hours` | number | `0.25` | Hours are rounded to this step. |
| `settings.hours.long_day_hours` | number | `10` | A day over this is flagged. |

Every `settings.hours` value must be a positive number. `settings set --set` needs a path that already exists (`hours.email_minutes`, not `hours.foo`).

## Entities

Eleven entities. Those marked "client" are stored inside a client and need `--client`.

### `client`

A key of `clients`. The name becomes part of file names, so it may use only letters, digits, `.`, `_`, and `-`, and starts with a letter or digit; two names that differ only by case are duplicates. `client add` prints the time zone it stored. A domain may be listed for one client only (compared without case). An author email may be listed for several clients (one personal git address is the owner's on each), but not twice for one client. `config.py client add woodgrove --set domains=woodgrove.com --set timezone=America/Toronto`.

| Field | Type | Default | Notes |
|---|---|---|---|
| `domains` | list of strings | `[]` | The client's email domains, used to place attendees and senders. Also managed one by one with the `domain` entity. |
| `timezone` | IANA name or null | the machine's zone, stored when the client is added | Day boundaries, timesheet dates, and week labels use it. An unknown name is rejected. Null means the machine's zone at run time. Windows needs `tzdata`. |
| `work_week` | list of `mon` to `sun` | `mon,tue,wed,thu,fri` | Non-empty, no repeats. The first day listed starts the week for `this-week` and `last-week`; the list also drives the standup's last workday, the look-ahead window (which workday and which work week come next; `references/sources.md`), and `--upcoming-days`. |

A client also holds the lists below. They are not set on `client add` but with their entities.

### `repo` (client)

Key `name`, the repo's name in item ids (`git:<client>:<name>:...`). Names must be unique within the client.

| Field | Type | Default | Notes |
|---|---|---|---|
| `path` | string | required | The repo's root folder, not a subfolder (a subfolder reads as "not a git repo"). Spaces are fine. `~` is expanded. |

`config.py repo add portal --client woodgrove --set path=D:/Work/Woodgrove/portal`. The `origin` remote of the repo decides whether GitHub and Bitbucket read it.

### `author-email` (client)

Key `email`: an address that the client's commits are written under. Plain value, no fields. A client with repos and no author emails is skipped with "no author emails configured". Matching ignores case and display names. `config.py author-email add alex.morgan@woodgrove.com --client woodgrove`.

### `domain` (client)

Key `domain`: one entry of the client's `domains`. Plain value. `config.py domain add woodgrove.com --client woodgrove`.

### `mailbox` (client)

Key `name`, unique across all clients (ignoring case). It appears in item ids, in `auth.py login <name>`, and in the token cache's file name, so it may use only letters, digits, `.`, `_`, and `-`, and starts with a letter or digit.

| Field | Type | Default | Notes |
|---|---|---|---|
| `address` | string | required | The mailbox's email address, bare: `name@example.com`, not `"Name" <name@example.com>`. It may not be another client's mailbox address (compared without case); two mailboxes of one client may share it, as in the example below. Its domain is the tenant for a Graph sign-in. |
| `backend` | string | required | `outlook-desktop` (classic Outlook over COM, Windows only) or `graph` (Microsoft Graph, any OS). |
| `folders` | list of strings | `Sent Items`, `Inbox`, `Inbox/*` | The folders to read. `Sent Items` and `Inbox` are the store's own folders in any Outlook language. Any other entry is a path from the store root (`Clients/Woodgrove`). A trailing `/*` means every subfolder, recursively, and not the folder itself: `Inbox/*` is every Inbox subfolder. Junk, Deleted Items, Drafts, and Archive are not read unless listed. A folder that does not exist skips that mailbox target with a reason. |
| `client_id` | string or null | `null` | An Azure app (client) id that replaces the default Microsoft Graph Command Line Tools app, for a tenant that blocks it. |
| `teams` | bool | `true` | Read Teams chats. Needs the `graph` backend or the Microsoft 365 connector; classic Outlook cannot. On `graph` it adds the `Chat.Read` consent. |
| `calendar` | bool | `true` | Read the calendar. |
| `transcripts` | bool | `false` | Read Teams meeting transcripts. Allowed only with the `graph` backend. |

```bash
python <skill-dir>/scripts/config.py mailbox add woodgrove-mail --client woodgrove --set address=alex.morgan@woodgrove.com --set backend=outlook-desktop --set 'folders=["Sent Items","Inbox","Inbox/*"]'
python <skill-dir>/scripts/config.py mailbox folders woodgrove-mail
python <skill-dir>/scripts/config.py mailbox add woodgrove-graph --client woodgrove --set address=alex.morgan@woodgrove.com --set backend=graph --set transcripts=true
python <skill-dir>/scripts/config.py mailbox update woodgrove-mail --client woodgrove --set 'folders=Sent Items,Inbox,Inbox/*,Clients/Woodgrove'
```

`mailbox folders <name>` prints the folder paths of that mailbox, one per line, to pick the `folders` entries from. For `outlook-desktop` it asks the running classic Outlook; for `graph` it uses the cached sign-in, or with `--sign-in` signs the mailbox in for this one command when the machine has no token cache (`sources.md`). It takes no `--client`.

### `jira` (client)

Key `site`: the Jira site host (`woodgrove.atlassian.net`). Jira items take the client whose `jira` entry names the site.

| Field | Type | Default | Notes |
|---|---|---|---|
| `projects` | list of strings | `[]` | Project keys to read. Empty means every project of the site. |

`config.py jira add woodgrove.atlassian.net --client woodgrove --set projects=WGB,PMNV`

### `bitbucket` (client)

Key `workspace`: the Bitbucket Cloud workspace.

| Field | Type | Default | Notes |
|---|---|---|---|
| `email` | string | required | The Atlassian account email that the API token belongs to (basic auth). |

`config.py bitbucket add woodgrove --client woodgrove --set email=alex.morgan@woodgrove.com`, then the owner stores the token with `auth.py bitbucket set-token woodgrove`. Only repos whose `origin` is on bitbucket.org in a configured workspace are read.

### `transcript-folder` (client)

Key `path`: a folder of exported transcripts (`.txt`, `.vtt`, `.srt`, `.md`, `.docx`). Plain value. Only its top level is read. `config.py transcript-folder add D:/Work/Woodgrove/transcripts --client woodgrove`.

### `audience`

Key `name`: who a report is for.

| Field | Type | Default | Notes |
|---|---|---|---|
| `clients` | map of client to level | `{}` | Every client must exist. A level is `full` (every section), `summary` (Highlights and Progress only, no email, meeting, chat, or transcript items), or `hours` (timesheet totals only). |
| `draft_mailbox` | string or null | `null` | The mailbox that `render.py draft` creates this audience's email drafts in (the account they are sent from). It may be any `outlook-desktop` mailbox in the config, under any client, including a client the audience does not cover. Setting it to a name that is no mailbox, or to a `graph` mailbox, is refused; so is removing that mailbox, or changing its backend to `graph`, while an audience names it. A config edited by hand into that state stops every script that loads it, naming the audience. |

```bash
python <skill-dir>/scripts/config.py audience add woodgrove-manager --set 'clients={"woodgrove":"full"}'
python <skill-dir>/scripts/config.py audience add fabrikam-manager --set clients=fabrikam=full,woodgrove=summary
python <skill-dir>/scripts/config.py mailbox add fabrikam-mail --client fabrikam --set address=alex.morgan@fabrikam.com --set backend=outlook-desktop
python <skill-dir>/scripts/config.py audience update fabrikam-manager --set draft_mailbox=fabrikam-mail
```

The two `fabrikam-manager` lines need a `fabrikam` client (`client add`, as for `woodgrove`), and `draft_mailbox` needs the `fabrikam-mail` mailbox added before it.

### `target`

Key `name`: a saved layout for `.xlsx` and `.csv` output (`render.py file --target <name>`).

| Field | Type | Default | Notes |
|---|---|---|---|
| `sheet` | string or null | `null` | The sheet to write in an `.xlsx` (created when missing on `--append`). Null uses `Report`, `Standup`, or `Timesheet`. |
| `header_row` | whole number, 1 or more | `1` | The row that holds the column names; columns are matched by those names. A `.csv` needs `1`. |
| `row_per` | `report`, `client`, or `item` | `report` | `report`: one row for the period (several clients merge into one row, each line starting `[Client]`). `client`: one row per client. `item`: one row per entry of `section`; for a timesheet, one row per timesheet row. |
| `section` | string or null | `null` | Required when `row_per` is `item`: the section whose entries become rows. |
| `columns` | map of column name to template | `{}` | Each value is a template (below). |

```bash
python <skill-dir>/scripts/config.py target add woodgrove-weekly-notes --set 'sheet=Weekly Notes' --set header_row=1 --set row_per=report --set 'columns={"Week Of":"Wk of {week_monday:%b %-d}","Person":"{me.name}","Wins / Highlights":"{highlights}","Why Anything Is Off Track":"{risks}","Blockers / Help Needed":"{blockers}\n{requests}"}'
```

Templates use `{field}` and `{field:format}`; `{{` and `}}` are literal braces. An unknown field is an error that lists the available ones. A cell that is only a number field (`{hours_total}`) stays a number so a sheet can sum it.

- Every row kind: `me.name`, `client`, `period_start`, `period_end`, `week_monday` (the Monday of the period's first day), `hours_total`.
- With `row_per` of `report` or `client`: the report's sections, as `- text` lines (`highlights`, `progress`, `meetings`, `blockers_and_risks`, `requests`, `action_items`, `focus` for a report; `done`, `today`, `blockers` for a standup), plus `blockers` and `risks` for a report, split from the `blocker` and `risk` tags.
- With `row_per` of `item`: `text`, `link`, `tag`, `date`, `source`; for a timesheet, `date`, `project`, `task`, `hours`, `basis`. A `section` of an `item` target is one of the report's sections (`action_items` and `focus` included) or `blockers` and `risks`.
- The old "Next steps" field is gone: the report has `{action_items}` and `{focus}` instead. A target whose `section` or column template still names it is refused with `next_steps was replaced by action_items and focus`. The check runs in config validation, so a config that holds such a target stops every script that loads the validated config (`collect.py`, `assign.py`, `timesheet.py`, `auth.py login`, `logout`, and `status`, `config.py check`, and `render.py` when it uses a target or a bare output type) until the target is fixed with `config.py target update` or `target remove`, which still run. The other `config.py` commands that change the config (`target add`, `client add`, and the rest) save through a validation of the whole config, so they too fail with `the change makes the config invalid and was not saved` until the stale target is fixed; the fix itself passes because it removes the problem. `auth.py bitbucket set-token` and `remove-token` read the config without validating it, so they still run, while `auth.py login`, `logout`, and `status` stop.
- Date fields take `strftime` codes. `%-d` and `%-m` give no leading zero on every OS, and `%b`, `%B`, `%a`, `%A` are English whatever the machine's locale.

### `rule`

Key `name`. Rules place items that no reader gave a client. They are checked in order and the first match wins; rules are checked before domains.

| Field | Type | Default | Notes |
|---|---|---|---|
| `match` | object | required | Non-empty. Keys, all of which must hold: `meeting_title` (case-insensitive substring of a meeting or transcript title), `email_subject` (case-insensitive substring of an email subject), `attendee` (an address, or `@domain.com` for a whole domain), `repo_path` (a glob such as `D:/Work/Woodgrove/*`, matched against the item's repo path with `/` separators, ignoring case). Values are non-empty strings. |
| `client` | string | required | An existing client. |

```bash
python <skill-dir>/scripts/config.py rule add heywoodgrove-sync --set 'match={"meeting_title":"HeyWoodgrove sync"}' --set client=woodgrove
python <skill-dir>/scripts/config.py rule add fabrikam-leads --set 'match={"attendee":"@fabrikam.com"}' --set client=fabrikam --before heywoodgrove-sync
```

`--before RULE` (rule `add` only) inserts the new rule ahead of an existing one.

## A whole client, step by step

```bash
python <skill-dir>/scripts/config.py init
python <skill-dir>/scripts/config.py me set --set name=Alex
python <skill-dir>/scripts/config.py client add woodgrove --set domains=woodgrove.com --set timezone=America/Toronto
python <skill-dir>/scripts/config.py author-email add alex.morgan@woodgrove.com --client woodgrove
python <skill-dir>/scripts/config.py repo add portal --client woodgrove --set path=D:/Work/Woodgrove/portal
python <skill-dir>/scripts/config.py mailbox add woodgrove-mail --client woodgrove --set address=alex.morgan@woodgrove.com --set backend=outlook-desktop
python <skill-dir>/scripts/config.py jira add woodgrove.atlassian.net --client woodgrove --set projects=WGB,PMNV
python <skill-dir>/scripts/config.py audience add woodgrove-manager --set 'clients={"woodgrove":"full"}'
python <skill-dir>/scripts/config.py check
```

## What the file looks like

```json
{
  "version": 1,
  "me": { "name": "Alex" },
  "settings": {
    "output_dir": null,
    "default_client": null,
    "allow_plaintext_token_cache": false,
    "hours": {
      "session_gap_minutes": 120,
      "session_lead_in_minutes": 30,
      "email_minutes": 5,
      "round_to_hours": 0.25,
      "long_day_hours": 10
    }
  },
  "clients": {
    "woodgrove": {
      "domains": ["woodgrove.com"],
      "timezone": "America/Toronto",
      "work_week": ["mon", "tue", "wed", "thu", "fri"],
      "author_emails": ["alex.morgan@woodgrove.com"],
      "repos": [{ "name": "portal", "path": "D:/Work/Woodgrove/portal" }],
      "mailboxes": [{
        "name": "woodgrove-mail", "address": "alex.morgan@woodgrove.com", "backend": "outlook-desktop",
        "folders": ["Sent Items", "Inbox", "Inbox/*"], "client_id": null,
        "teams": true, "transcripts": false, "calendar": true
      }, {
        "name": "woodgrove-graph", "address": "alex.morgan@woodgrove.com", "backend": "graph",
        "folders": ["Sent Items", "Inbox"], "client_id": null,
        "teams": true, "transcripts": true, "calendar": true
      }],
      "jira": [{ "site": "woodgrove.atlassian.net", "projects": ["WGB", "PMNV"] }],
      "bitbucket": [{ "workspace": "woodgrove", "email": "alex.morgan@woodgrove.com" }],
      "transcript_folders": []
    }
  },
  "audiences": { "woodgrove-manager": { "clients": { "woodgrove": "full" }, "draft_mailbox": "woodgrove-mail" } },
  "targets": {},
  "rules": [
    { "name": "heywoodgrove-sync", "match": { "meeting_title": "HeyWoodgrove sync" }, "client": "woodgrove" }
  ]
}
```
