# Sources reference

Every source becomes items of one shape (see `connectors.md` for the schema). At run time a source that is not configured, not installed, not signed in, or failing is skipped with a one-line reason, and the run goes on. A source with nothing to read in the period is `ok (0 items)`, never skipped.

## The sources

| Source (`--sources` name) | Backend | Reads | Ready when |
|---|---|---|---|
| Git (`git`) | `git log --all` per repo | Commits by the client's `author_emails`, no merge commits, one per hash, with a diffstat, placed by author date | `git` is installed, the client has author emails, and each repo path is a git repo |
| GitHub (`github`) | `gh`, the active account | Pull requests opened, reviews given, and review comments, in the period | `gh` is installed and signed in, and the repo's `origin` is on github.com |
| Bitbucket Cloud (`bitbucket`) | REST API with an Atlassian API token from the keychain, one per workspace | Pull requests opened, approved, and commented on | A token is set for the workspace, and the repo's `origin` is on bitbucket.org in a configured workspace |
| Classic Outlook (`outlook-desktop`) | COM through `pywin32`, Windows only | The mailbox's configured folders and its calendar | Windows, classic Outlook (not the new Outlook), and the account is in the Outlook profile |
| Microsoft Graph (`graph`) | `msal` sign-in, any OS | The same mail and calendar, plus Teams chats and Teams meeting transcripts, each optional | Signed in with `auth.py login`, with consent granted |
| Transcript folder (`transcripts`) | Files in a configured folder | One meeting per `.txt`, `.vtt`, `.srt`, `.md`, or `.docx` file, dated from its name, its metadata, or its modified time | The folder exists |
| Microsoft 365, Jira, notetakers | Connectors, read by the agent | See `connectors.md` | Their tools are in the session |

The local sources run in the order `git`, `github`, `bitbucket`, `outlook-desktop`, `graph`, `transcripts`. A source "is configured" for a client when the client has repos (`git`), a repo whose origin is on github.com (`github`), a `bitbucket` entry (`bitbucket`), a mailbox with that backend (`outlook-desktop`, `graph`), or transcript folders (`transcripts`). Otherwise the state is `skipped <source> <client> - not configured`, and the reader is never called.

## States

`collect.py run`, `config.py check`, and `collect.py note` print one line per source, client, and target:

```
ok git vigilix portal 12 items
ok outlook-desktop vigilix vigilix-mail 0 items
skipped graph vigilix vigilix-graph - not signed in; run auth.py login vigilix-graph
skipped github vigilix - not configured
```

The chat answer starts with a `Sources:` line built from the same states, showing only the clients of the report (every client in a combined report), for example `Sources: git ok (12), graph skipped: admin consent required`. `config.py check` prints `ok` for "ready" (nothing is read) and ends with `N ready, M skipped, K not configured`.

Common skip reasons and the fix:

| Reason | Fix |
|---|---|
| `git is not installed` | Install git. |
| `no author emails configured` | `config.py author-email add <email> --client <c>`. |
| `path not found: <folder>` | Correct the repo `path`. |
| `not a git repo` | The path must be the repo's root folder. A subfolder of a repo reports this. |
| `gh not installed`, `gh not signed in` | Install `gh`, then `gh auth login`. |
| `no Bitbucket token for <workspace>; run auth.py bitbucket set-token <workspace>` | The owner stores the token (see below). |
| `not Windows`, `pywin32 not installed`, `classic Outlook not available` | `outlook-desktop` needs Windows, `pywin32`, and classic Outlook. Use the `graph` backend or the Microsoft 365 connector. |
| `account <address> not in Outlook` | Add the account to the Outlook profile. |
| `folder '<entry>' not found` | A configured `folders` entry does not exist; the whole mailbox target is skipped. Run `config.py mailbox folders <name>` and correct `folders`. |
| `not signed in; run auth.py login <mailbox>` | Ask the owner, then sign in (below). |
| `folder not found` (transcripts) | Correct or remove the `transcript-folder`. |

## Git, GitHub, Bitbucket

- Repo paths are repo roots. Git is run with the repo's own folder as the ceiling, so a subfolder never climbs into a parent repo. A repo with no commits is `ok (0 items)`. Git runs in the C locale (so its error texts are matched in English on any machine); a repo's `origin` is read once per run.
- A client's commits are matched by `author_emails`, case-insensitively and on the bare address. Two config repos of one client on the same folder are read once, under the first one's name.
- GitHub and Bitbucket read a repo only when its `origin` remote is on that host. A repo on neither is read by git alone. The GitHub sign-in is checked for github.com only (`gh auth status --hostname github.com`). Two config repos with the same origin are read once. A remote through an SSH alias (`git@github-work:acme/web.git` with a `Host github-work` entry in `~/.ssh/config`) is resolved with `ssh -G -- <host>` (5-second timeout; if `ssh` fails the host is kept as written; a host that starts with `-` is never passed to `ssh`), and `ssh.github.com` and `altssh.bitbucket.org` count as `github.com` and `bitbucket.org` without running `ssh`. GitHub searches pull requests updated since the period start, with no upper bound, and keeps those opened, closed, or reviewed in the period. A GitHub search holds at most 200 pull requests: a full page prints a `WARNING:` on stderr, and only a period that starts later reads the rest.
- A Bitbucket target is a repo; the token is stored with `auth.py bitbucket set-token <workspace>` (the owner runs it in a terminal and types or pipes the token; it is never an argument). The workspace name is matched to the configured spelling, ignoring case.

## Mail and calendar (`outlook-desktop` and `graph`)

Each mailbox reads its own store, never the profile's default store, so two accounts in one Outlook profile never mix.

- A mailbox's `folders` are read. `Sent Items` and `Inbox` are the store's own folders; other entries are paths from the store root, and `Inbox/*` means every Inbox subfolder. A configured folder that does not exist skips that mailbox target with a reason.
- Sent items count as work done. So does mail from the mailbox's own address that sits in another configured folder (a rule that files sent copies into a project folder), except a copy of a mail that also sits in Sent Items, which stays received so one mail never counts twice. Graph mailboxes follow the same rule.
- Only real mail is counted. Meeting requests and responses, task requests, recalls, and sharing invitations in a mail folder are not mail and are left out (an Outlook item counts when its `MessageClass` is empty or starts with `IPM.Note`; a Graph message counts when it has no `@odata.type` or `#microsoft.graph.message`). Meetings come from the calendar.
- A recipient or attendee that is a distribution list or a group with no resolvable address is left out of `people`.
- A calendar that Outlook cannot read keeps the mailbox's mail and prints a `WARNING:` on stderr. Items Outlook fails to read (not ones that are simply not mail) are counted in a `WARNING:` line with the mailbox name.
- Outlook stores local wall-clock times. A time in the hour repeated by a fall-back change is read as its first occurrence, and a time inside a spring-forward gap with the offset from before the change.
- Received mail is kept as context when it is in a conversation the owner took part in. "Same conversation" is the conversation id, or the subject with reply and forward prefixes removed, which also catches a forward started as a new thread. The prefixes handled include `RE:`, `FW:`, `AW:`, `WG:`, `SV:`, `TR:`, `RV:`, `RE[2]:`, repeated `RE: RE: Fw:`, and the Arabic and Chinese forms.
- Received mail marked high importance or flagged is kept even when the owner never replied, with the `important` or `flagged` flag.
- Received mail counts no hours and never counts as work done. It feeds "Requests and notifications" and "Next steps".
- Calendar events count as meetings when accepted or organized, busy (not free), timed (not all-day), and not canceled. Events ahead of the period (`--upcoming-days`) carry the `upcoming` flag.
- Teams: classic Outlook cannot read Teams. An `outlook-desktop` mailbox with `teams: true` is covered by the Microsoft 365 connector when it is signed in to that address (`connectors.md`); otherwise the agent records Teams as skipped for the mailbox.
- `config.py check` may start classic Outlook (it dispatches COM). It reads no mail and signs in nowhere.

### Graph targets

A `graph` mailbox is read as independent targets, so a missing consent for one data type does not hide the others:

- `<name>`: mail and calendar.
- `<name> teams`: Teams chats (when `teams` is true).
- `<name> transcripts`: Teams meeting transcripts (when `transcripts` is true).

The chat list is read with `$expand=members,lastMessagePreview`. A Teams chat with no last-message preview cannot be ruled out by date, so it is opened. A transcript that Graph no longer has (404) is skipped and the rest of its series is still read. A target the sign-in cannot serve is `skipped` with its own reason. A 401 or 403 from Graph names the consent that is missing (`Mail.Read and Calendars.Read`, `Chat.Read`, or `OnlineMeetings.Read and OnlineMeetingTranscript.Read.All`) and points to `references/admin-consent-request.md`.

### Signing in (`auth.py login <mailbox>`)

- The default app is the public Microsoft Graph Command Line Tools app (`14d82eec-204b-4c2f-b7e8-296a70dab67e`). A mailbox's `client_id` replaces it for a tenant that blocks that app.
- The sign-in opens a browser window that the owner must finish; the agent asks first and never runs it unattended. `--device-code` is used when asked for, and as the fallback when no browser can open.
- A network failure during the browser sign-in is reported as such (the device code flow would fail too); only a missing or unusable browser falls back to the device code. The authority is the mailbox's own tenant, taken from its address domain (`https://login.microsoftonline.com/<domain>`), never `/common`.
- Scopes: `Mail.Read` and `Calendars.Read`; `Chat.Read` when `teams` is on; `OnlineMeetings.Read` and `OnlineMeetingTranscript.Read.All` when `transcripts` is on. All are delegated and read-only.
- Tokens go to an encrypted msal cache, `<home>/tokens/<mailbox>.bin` (DPAPI on Windows, Keychain on macOS, libsecret on Linux), one per mailbox.
- With no OS-encrypted store and `settings.allow_plaintext_token_cache` false, no cache is kept: `auth.py login` prints a warning and its sign-in does not persist. Such a mailbox is read with `collect.py run --sign-in [MAILBOX,...]` (no value: every Graph mailbox without a token cache): the owner signs in during the run (a browser window; the device code flow on stderr when no browser opens), the sign-in is held in memory for that run only (a token that expires mid-run is refreshed from it, and a 401 from Graph is retried once with a fresh token), and the next run asks again. `config.py mailbox folders <name> --sign-in` does the same for one listing. Without `--sign-in`, the mailbox is skipped with `no token cache on this machine; collect with --sign-in, or set allow_plaintext_token_cache`. A mailbox that has a token cache is never signed in this way: use `auth.py login`. The other fix is to install a keyring (Credential Manager, Keychain, libsecret) or set `allow_plaintext_token_cache` to `true` (a plain file: on Windows it relies on the permissions of the user profile; on macOS and Linux the folder and file are owner-only).
- `auth.py status` shows `token set` or `no token` per Bitbucket workspace and `signed in` or `not signed in` per Graph mailbox (with the `--sign-in` hint when the machine has no token cache). It reads the cache only, creates nothing, and shows `error: <reason>` for a token cache that cannot be read.

| Error | Meaning | Fix |
|---|---|---|
| `admin consent required` (`AADSTS65001`, `AADSTS90094`) | The tenant requires an admin to approve the app's permissions | Send `admin-consent-request.md` to the client's IT admin. The mailbox stays skipped until then. |
| `this app is blocked for your account in <tenant>; set a client_id` (`AADSTS50105`) | The tenant blocks the default app | Ask the admin for an approved app registration, then `config.py mailbox update <name> --client <c> --set client_id=<id>`. |
| `device code sign-in blocked; use interactive sign-in` (`AADSTS50199`, `AADSTS530033`) | The tenant forbids the device code flow | Run `auth.py login <name>` without `--device-code`, on a machine with a browser. |
| `not signed in; run auth.py login <name>` | The mailbox has a token cache but no sign-in in it | Sign in with `auth.py login <name>`. |
| `no token cache on this machine; collect with --sign-in, or set allow_plaintext_token_cache` | No OS-encrypted store, and the plaintext cache is off | Add `--sign-in` to the `collect.py run` call, or install a keyring, or set the setting. |
| `msal is not installed` | A dependency is missing | `python -m pip install -r <skill-dir>/requirements.txt` (ask the owner first). |

## Transcript folders

Each folder is one target and only its top level is read. `.txt`, `.md`, `.vtt`, `.srt`, and `.docx` files (text in UTF-8, UTF-16, or UTF-32 with a BOM, or UTF-8 without one) become `transcript` items; other files are ignored. A file's start comes from a date in its name (`2026-12-08 1430 Sprint review.vtt`, in the client's time zone; a time that does not exist because the clocks skip it, such as 02:30 on a spring-forward night, is read with the offset from before the change), else the `.docx` created property, else its modified time. A `.vtt` or `.srt` file also gives the speakers and an end (the start plus the last cue's end). A file whose name date is more than a day outside the period is not read. A file that cannot be parsed is skipped with a `WARNING:` on stderr (without `python-docx`, every `.docx`), and the other files still count. Without `--deep`, a transcript's text in `detail` is cut at 2000 characters; with it, the full text is kept. Teams transcripts from Graph follow the same cut.

## Item ids by source

| Source | Id |
|---|---|
| Git | `git:<client>:<repo>:<first 12 hex of the hash>` |
| GitHub | `github:<client>:<repo>:pr:<number>`, `github:<client>:<repo>:review:<id>`, `github:<client>:<repo>:review-comment:<id>` |
| Bitbucket | `bitbucket:<client>:<repo>:pr:<number>`, with `:approval` or `:comment:<id>` for reviews |
| Classic Outlook | `outlook:<mailbox>:<id>` |
| Graph | `graph:<mailbox>:<id>`, `graph:<mailbox>:chat:<id>`, `graph:<mailbox>:transcript:<id>` |
| Transcript folder | `transcripts:<client>:<folder hash>:<file name>` |
| Connectors | `jira:<KEY>`, `jira-worklog:<id>`, and a `<connector>:` prefix for the others (`connectors.md`) |

An id repeated across the run's item files keeps the first; `assign.py` counts the dropped ones as `duplicate_ids`.
