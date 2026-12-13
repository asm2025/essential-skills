# Connectors reference

The local readers cannot see Jira, the notetakers, or the Microsoft 365 account the session is signed in to. You read those through the session's connectors and write the results as items, in the same shape the readers use, into the run folder. `assign.py` then treats them like any other items. Only the connectors the session has can be used: a missing one is recorded as skipped, and the run goes on.

## Item format

Each line of `<run>/items-connector-<name>.jsonl` is one JSON object (UTF-8 with or without a byte order mark, never UTF-16 such as a PowerShell `>` redirect writes; one per line, no wrapping array). `<name>` is `m365`, `jira`, or the notetaker's name (`fathom`, `fireflies`, `otter`, `granola`, `tldv`, `read-ai`, `zoom`).

```json
{
  "id": "jira:PMNV-33",
  "source": "jira",
  "kind": "jira_issue",
  "client": "woodgrove",
  "start": "2026-12-08T10:05:00-05:00",
  "end": null,
  "title": "PMNV-33: Fix agent name in patch report",
  "detail": "status: In Review",
  "link": "https://woodgrove.atlassian.net/browse/PMNV-33",
  "people": [],
  "refs": ["PMNV-33"],
  "flags": [],
  "project": "PMNV",
  "thread": null,
  "sources": []
}
```

- Required: `id`, `source`, `kind`, `start`, `title`. Optional: `end` (null), `detail` (empty), `client` (null), `link` (null), `people` (empty), `refs` (empty), `flags` (empty), `project` (null), `thread` (null), `sources` (empty). An unknown key makes `assign.py` exit `1` naming the file and line.
- `id` is unique across the whole run. Use the prefixes below; a repeated id keeps the first item.
- `start` and `end` are ISO 8601 with a UTC offset (`2026-12-08T10:05:00-05:00` or a `Z` suffix). A time with no offset is refused. Connectors often give a wall-clock time and a zone name (`dateTime` and `timeZone`) or an offset written `-0500`: convert to a real offset, write it with a colon (`-05:00`), and drop fractions of a second.
- `kind` is one of `commit`, `pull_request`, `review`, `email_sent`, `email_received`, `meeting`, `chat`, `jira_issue`, `jira_worklog`, `transcript`. Connector items use `email_sent`, `email_received`, `meeting`, `chat`, `jira_issue`, and `jira_worklog`.
- `flags` hold only these: `important` (high-importance mail), `flagged` (flagged mail), `action_item` (a meeting that has action items for the owner), `upcoming` (ahead of the run: not work done, never counts hours, never merged; an event that has not happened, an open Jira issue nothing in the period touched, or an open pull request). `multi_client` is set by `assign.py`, never by you.
- `people` holds bare lowercase SMTP addresses only (`alex.morgan@woodgrove.com`, not `"Alex" <Alex.Morgan@Woodgrove.com>`). A display-name form is normalized to the bare address; a value that is not an address (a display name alone, an Exchange `/O=...` path) is refused, and `assign.py` exits `1` naming the file and line. Drop such values before writing the item. It lets `assign.py` place the item by domain.
- `refs` holds the issue keys (`PMNV-33`) found in the title and detail; it links commits, pull requests, and Jira work on the same task. `project` is the Jira project key.
- `detail` is short: the sender or recipients, a status, a summary. Keep full transcripts out unless `--deep` was given (then cut at a sensible length, never email bodies).
- `client` is set only when the source belongs to one client (below). Otherwise it is `null` and `assign.py` places the item by rules, then domains, then by the one client whose meeting it duplicates (a recording with two clients' people included), then `settings.default_client` (which never takes a meeting with two clients' people, nor a recording linked to one), else Unassigned.

## The period

Each client's period is in `<run>/run.json`: `clients.<name>.start` and `.end` (ISO with offset; the period is start inclusive, end exclusive), `.tz`, `.upcoming_end` (always set: the end of the look-ahead window, or the end of `--upcoming-days` when given; `references/sources.md` has the window), and `.ahead_label` (the text for the following period, for example `the week of Dec 14`). `created` at the top of `run.json` is the run's time. Query each connector for the span that covers every client the connector's items could belong to, then drop any item whose `start` is outside the period of its client (outside `[now, upcoming_end)` for an `upcoming` item). Connectors widen date filters and report times in other zones, so always check the item's own start.

## Recording the state

After reading a connector (or deciding not to), record one state per source and client so it shows in the answer:

```bash
python <skill-dir>/scripts/collect.py note --run <run> --source jira --client woodgrove --status ok --count 14
python <skill-dir>/scripts/collect.py note --run <run> --source jira --client fabrikam --status skipped --reason "Atlassian connector not in this session"
```

`--status` is `ok` or `skipped`; `--count` is the number of items written (`ok` only); `--reason` says why for `skipped`. For a source whose items have no client (the notetakers), record it for each client of the run, with the full count on the first and `--count 0` on the others, so the `Sources:` line adds up to the real total. The same rule applies to Microsoft 365 items whose `client` is null.

## Microsoft 365 connector

Tools: `get_me`, `outlook_email_search`, `outlook_calendar_search`, `chat_message_search`, `teams_list_chats`. It reads the signed-in account only, so call `get_me` first: its `mail` is the account's address (`userPrincipalName` when `mail` is null). Items go to `items-connector-m365.jsonl` with `source` `m365-connector`.

**Which client.** Items take the client of the configured mailbox whose address is this account (compare case-insensitively across every client's `mailboxes`). When no mailbox names the address, `client` is `null`.

**The local backend wins per data type.** When a local mailbox covers the address, do not query mail and calendar through the connector: the readers already did.

| Mailbox that covers the address | Mail and calendar | Teams chat |
|---|---|---|
| `graph` | Local reader | Local reader (`<name> teams`) |
| `outlook-desktop` | Local reader | Connector, when the mailbox has `teams: true` |
| None | Connector | Connector |

When an `outlook-desktop` mailbox has `teams: true` and the connector is missing or signed in to a different address, classic Outlook cannot read Teams, so record it:

```bash
python <skill-dir>/scripts/collect.py note --run <run> --source teams --client <c> --status skipped --reason "outlook-desktop cannot read Teams; use the graph backend or the Microsoft 365 connector for <address>"
```

**Mail.** `outlook_email_search` with `folderName` `Sent Items` and `afterDateTime` and `beforeDateTime` set to the period's start and end (ISO times; do not send `query` or `recipient` together with dates and a folder). Page with `offset` while the last item gives `nextOffset` (25 per page). Then the same with `folderName` `Inbox` for received mail. Apply the mail rules from `sources.md`: keep sent mail; keep received mail in a conversation the owner wrote in (same normalized subject, reply and forward prefixes removed), or marked high importance or flagged. Drop the rest.

| Item field | From |
|---|---|
| `id` | `m365-connector:<message id or URI from the result>` |
| `kind` | `email_sent` for Sent Items, `email_received` for kept received mail |
| `start` | The sent time (sent) or received time (received) |
| `title` | The subject, or `(no subject)` |
| `detail` | `to: a, b, c +N` for sent mail (first three), `from: x` for received |
| `people` | Sender and recipients, as bare addresses |
| `refs` | Issue keys in the subject |
| `flags` | `important` and `flagged` where the result shows them |
| `link` | The message's web link when the result has one |
| `thread` | The conversation id, else the normalized subject |

**Calendar.** `outlook_calendar_search` with `query` `*`, `afterDateTime` and `beforeDateTime` as above. Keep events that count as meetings, as the readers do: accepted or organized, shown busy (not free), timed (not all-day), not canceled. Then a second search from now to `upcoming_end` for the events ahead, skipping ids already seen, each with the `upcoming` flag.

| Item field | From |
|---|---|
| `id` | `m365-connector:<event id or URI>` |
| `kind` | `meeting` |
| `start`, `end` | The event's start and end, converted to a real offset |
| `title` | The subject |
| `detail` | `response: accepted` (or `organizer`) |
| `people` | Organizer and attendees, as bare addresses |
| `link` | The event's web link |
| `flags` | `upcoming` for an event ahead |

**Teams chat.** `chat_message_search` with `query` `*`, `sender` set to the account's address, and the same dates. Only the owner's own messages are work. Page with `offset`. The search gives no chat topic or members, so first list the chats with `teams_list_chats` (page with `cursor` while the last item gives `nextCursor`) and look up each message's chat by its id. Each message becomes `kind` `chat`, `id` `m365-connector:chat:<message id>`, `title` `Teams <label>`, `detail` the message text on one line (never long), `people` the chat's members as bare addresses, `refs` the issue keys in the chat topic and the text, `thread` the chat id. The label is the one the Graph reader writes: the chat's topic; else `chat with` and the other members' display names (the first three, then `+N`); else `chat`. A channel post, or a message whose chat is not in the list, gets the label `chat` and empty `people`. Never guess a chat's name or members from the message text. Record its state with `--source teams`.

Record the mail and calendar state with `--source m365-connector`, under the mailbox's client. When `client` is null, record it under each client of the run with the full count on the first client and `--count 0` on the others, as for the notetakers.

## Atlassian Jira

Tools: `getAccessibleAtlassianResources` (the sites and their `cloudId`), `searchJiraIssuesUsingJql`, and `atlassianUserInfo` (the owner's account id). Items go to `items-connector-jira.jsonl` with `source` `jira`.

**Which client.** Match each site to the client whose `jira` entry has that `site` (`config.py jira list --client <c>`). An item's `client` is that client. A site no client names is not read. Restrict the query to the entry's `projects` when it lists any.

**Queries** (use each client's period from `run.json`, in the client's zone; check the exact times afterward, since Jira reads them in the owner's profile zone). `<start>` and `<end>` are `yyyy-MM-dd HH:mm`, for the `updated` field. `<first day>` and `<last day>` are `yyyy-MM-dd`: the start's date, and the day before the end's date (the period's end is exclusive), for the fields and functions that take dates only.

- Issues the owner touched: `issuekey in updatedBy("<account id>", "<first day>", "<last day>")`, with `AND project in (WGB, PMNV)` when the entry has projects. `updatedBy` is a function, so it needs `issuekey in`; it takes the owner's account id (`atlassianUserInfo`), not `currentUser()`; and it takes dates only, never a time.
- Work the owner logged: `worklogAuthor = currentUser() AND worklogDate >= "<first day>" AND worklogDate <= "<last day>"`. Request the `worklog` field (with `summary`, `status`, `project`, `updated`) so each worklog's `started` and `timeSpentSeconds` are known.
- Issues assigned to the owner and updated in the period: `assignee = currentUser() AND updated >= "<start>" AND updated < "<end>"`.
- Open issues assigned to the owner, whatever their update date: `assignee = currentUser() AND statusCategory != Done`, with the same `project in (...)` restriction. Request `duedate` and the sprint field with `summary`, `status`, `project`, and `updated`. These are the open work that action items and focus point at.

Page with `nextPageToken`: pass the previous response's token (`pageInfo.endCursor` in the current connector) while `hasNextPage` is true. The sprint is a custom field with a site-specific id (`customfield_<n>`): asking for `sprint` by name returns nothing, so request the issues with `view` `evidence` (the custom fields come back under `fields.customFields`) or pass the site's sprint field id.

| Item | Field | From |
|---|---|---|
| `jira_issue`, one per issue | `id` | `jira:<KEY>` |
| | `start` | The issue's `updated` time when it falls in the period; else the period's start; for an open issue that nothing in the period touched, the run's time (`run.json` `created`) |
| | `title` | `<KEY>: <summary>` |
| | `detail` | `status: <name>`, then the due date and sprint when known: `status: In Progress; due 2026-12-18; sprint WGB 42` |
| | `flags` | `upcoming` for an open issue that nothing in the period touched (it counts no hours and is never merged); none for an issue the period touched |
| | `link` | `https://<site>/browse/<KEY>` |
| | `project`, `refs` | The project key, `["<KEY>"]` |
| `jira_worklog`, one per worklog of the owner | `id` | `jira-worklog:<worklog id>` |
| | `start` | The worklog's `started`, with the offset written `-05:00` |
| | `end` | `started + timeSpentSeconds` |
| | `title`, `project`, `refs`, `link` | As for the issue |
| | `detail` | `logged 1h 30m`, then the worklog comment on one line |

An issue can come back from several queries. Run the queries in the order above, with the open-issues query last, write each issue once, and skip a key you have already written: the first item of a repeated id wins (`assign.py` keeps the first and counts the rest as `duplicate_ids`), so the version from the period queries (its real `updated` time, no `upcoming` flag) must be written before the open-issues version (the run's time, `upcoming`). An open issue the period touched is therefore never flagged `upcoming`.

A `jira_worklog` item counts hours only with an `end`, so always set `end = started + timeSpentSeconds`. Keep only worklogs whose author is the owner and whose `started` is in the period. A search result may carry only the first worklogs of an issue: when its worklog `total` is larger than the entries returned, say so in the state's `--reason`.

```bash
python <skill-dir>/scripts/collect.py note --run <run> --source jira --client woodgrove --status ok --count 14
```

## Fathom

Tools: `list_meetings`, `get_meeting_summary`, `get_meeting_transcript`, `get_identity`. Items go to `items-connector-fathom.jsonl` with `source` `fathom`.

Call `list_meetings` with `include_summary` and `include_action_items` true, `created_after` and `created_before` set to the period (ISO times, UTC), `max_pages` 3 or more, and `recorded_by` set to the owner's address (`get_identity`). When the owner's own recordings return none, retry with `recorded_by` omitted, which lists every accessible meeting: the owner may have attended a meeting that someone else recorded. Drop meetings the owner did not attend: keep a meeting only when the owner recorded it or the owner's name (`get_identity`) is among its invitees.

Use the meeting's summary and action items as `detail`. Call `get_meeting_transcript` (with the meeting's `url`, three at most per query) only with `--deep`, or when a meeting has no summary.

What Fathom gives (seen live): `list_meetings` returns each meeting's date only, with no start time and no length, and lists invitees mostly by display name. `get_meeting_summary` and `get_recording_by_url` add no time either. So:

- **Times.** Take `start` and `end` from the matching calendar meeting in the run's reader items (`items-outlook-desktop.jsonl` or `items-graph.jsonl`): same date in the client's time zone, and the same title ignoring case and punctuation. The recording then merges into that meeting and takes its client. When no calendar meeting matches, set `start` to 00:00 of the meeting's date in the time zone of the client it is for (the machine's zone when that is unclear) and leave `end` null: the item counts no hours and is never merged, so rules and domains place it, else it stays Unassigned for the owner to place (Workflow step 8).
- **People.** Keep only the invitees given as an email address; drop the display names. A recording with no addresses is placed by its merge, a rule, or the owner.

Mapping, shared by all notetakers: `id` `fathom:<recording_id>`, `source` `fathom`, `kind` `meeting`, `start` the meeting's start, `end` its start plus its length when the length is given (a notetaker meeting with no calendar event then counts its recording's length as hours; without a length, leave `end` null), `title` the meeting title, `detail` the summary then `Action items:` and one line each, `flags` `action_item` when action items for the owner exist, `link` the recording's URL, `people` the invitees' bare addresses, `refs` issue keys in the title. `client` is `null`. Set `end` whenever you can: from the recording's length, or from the matching calendar event's end when the meeting has one. `assign.py` merges a recording into a matching calendar meeting and takes its client only when both items have a `start` and an `end`; an item with no `end` is never merged and keeps its own client, placed by rules and domains, else left in Unassigned.

## Fireflies, Otter, Granola, tl;dv, Read.ai, Zoom

Use whichever of these the session has. The tool names differ: look for the vendor's search or list tools, search the period by date, and take each meeting's summary and action items; fetch the transcript only with `--deep`, or when a meeting has no summary. Write `items-connector-<name>.jsonl` (`fireflies`, `otter`, `granola`, `tldv`, `read-ai`, or `zoom`) with the Fathom mapping above, with `id` `<name>:<meeting id>` and `source` the same name. Record each state with `collect.py note --source <name>`. A vendor that is not in the session needs no note unless the owner asked for it.

## Merged duplicates

One meeting can arrive as a calendar event, a notetaker recording, a Teams transcript, and a transcript file. `assign.py` merges `meeting` and `transcript` items whose times overlap by at least half of the shorter one and that share a title (ignoring case and punctuation) or an attendee. Merging needs both a `start` and an `end` on each item: an item with no `end` is never merged, and keeps its own client (placed by rules and domains, else Unassigned). The calendar's times and client win, and the merged item lists its sources in `sources`. You do not merge items yourself; give each one an `end` when you can.
