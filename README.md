# essential-skills

Agent skills. Each folder under `skills/` is self-contained: a `SKILL.md` the agent follows, plus any `scripts/` and `references/` it uses.

| Skill | What it does |
|---|---|
| [`document-website`](skills/document-website/SKILL.md) | Screenshots a website with the Playwright MCP, annotates the screenshots (arrows, numbered badges, highlight boxes, labels), and builds a step-by-step tutorial as Word, Markdown, or self-contained HTML, and as PDF when you ask for one. A style file styles the markers and the document; see the [style file example](skills/document-website/references/style-file.md). |
| [`md2clip`](skills/md2clip/SKILL.md) | Converts Markdown (an agent's answer, text you copied, or a file) to styled HTML and copies it to the clipboard, ready to paste as formatted text into Outlook, Word, Teams, or any rich-text app. It can write an HTML file instead. |
| [`work-summary`](skills/work-summary/SKILL.md) | Summarizes what you worked on for one or more clients, from git, GitHub, Bitbucket, Outlook and Teams, Jira, meeting notetakers, and transcript files. It writes a manager report, a timesheet with confirmed hours, or standup notes, in chat, as a `.md`, `.html`, `.xlsx`, or `.csv` file, or as a draft email in classic Outlook. It keeps each client's data apart and writes each manager's report from only that manager's clients. |

## What `document-website` can do

- **Capture pages, including ones that scroll inside a box.** It screenshots through the Playwright MCP. When the page's content scrolls inside a panel instead of the window (app shells, a scrolling `body`), it detects that box and grows the window so the whole content lands in one screenshot. See [full page](skills/document-website/references/full-page.md).
- **Annotate screenshots.** Arrows, numbered circles, highlight boxes, and text labels, with right-to-left text support. The marker schema is in the [annotation spec](skills/document-website/references/annotation-spec.md).
- **Color markers from options or a style file.** Colors come from the marker itself, then `--color`/`--bg`/`--fg`, then a JSON style file (`--style`), then the built-in defaults.
- **Keep markers readable automatically.** Auto-contrast samples the pixels around each marker and swaps a color that would blend into the screenshot (and the text inside circles and labels), with a `[warn]` line for every change. Turn it off with `--no-auto-contrast`, per marker, or in the style file.
- **Build the tutorial as Word, Markdown, HTML, or PDF.** The `--output` extension picks the format. PDF is only made when you ask for it, through Word (Windows), LibreOffice, or Chrome/Edge, whichever is installed (`--pdf-engine` forces one).
- **Follow your template or a reference document.** Build inside a Word `.docx` or `.dotx` template (`--template`) and keep its styles, page setup, headers, and footers. Or have the agent copy the look and structure of a Word or PDF reference document; `describe_docx.py` prints a Word file's fonts, colors, page setup, and outline. See [templates and reference documents](skills/document-website/references/templates.md).
- **Style the document from the same style file.** Fonts, sizes, colors, alignment, and page size and margins for Word and PDF output, plus CSS for HTML (`--css`). The style file wins over a template for the keys it names. See the [style file example](skills/document-website/references/style-file.md).
- **Use any Playwright browser mode and keep a sign-in.** Headed, headless, isolated, or your own Chrome (through a second server). A saved sign-in goes only in a git-ignored temp folder and is a live session secret, never to be committed. See [browser modes](skills/document-website/references/browser-modes.md).

## What `md2clip` can do

- **Take Markdown from anywhere.** The agent's own answer (or the part you point at), text you copied (`--clip`), or a `.md` file.
- **Paste as formatted text.** The HTML uses inline styles only (Calibri 11pt, blue table headers, striped rows), which is what survives a paste into Outlook and Word. The original Markdown goes on the clipboard too, as plain text, for plain-text apps (Windows and macOS).
- **Handle the Markdown agents write.** Tables with alignment, nested lists with 2-space indents, strikethrough, task lists (shown as ☑ and ☐), bare URLs as links, code blocks, and raw HTML.
- **Bring images along.** Local images become `file:///` links that Outlook and Word embed when you paste, scaled down to 720 pixels wide by default (`--img-width`). With `-o page.html`, they are embedded in the file instead.
- **Work on Windows, macOS, and Linux.** Windows and macOS need nothing extra; Linux needs `wl-clipboard` (Wayland) or `xclip` (X11).

## What `work-summary` can do

- **Collect from every place the work shows up.** Local git repos, GitHub (through `gh`), Bitbucket, classic Outlook over COM, Microsoft Graph (mail, calendar, Teams chats and transcripts), and folders of exported transcripts, plus Jira, Microsoft 365, and meeting notetakers such as Fathom through the connectors the agent session has. A source that is not set up or not signed in is skipped, and the answer says so.
- **Keep clients apart.** Each item is assigned to a client by its source, then your rules, then email domains; an item that matches two clients stays Unassigned. A report for one manager is built from only that audience's clients, each at its own detail level (`full`, `summary`, or `hours`), and the filter runs in code, not in the prompt.
- **Three report types.** A weekly or monthly manager report, a timesheet, and standup notes, for any period (`today`, `last week`, `--from` and `--to`). Standup notes start from the notetaker recap of your last standup meeting when there is one.
- **Action items and what comes next.** A manager report lists your own action items (from meeting recaps, mail waiting on your reply, open Jira issues with a due date or sprint ahead, and pull requests waiting on your review or fix) and a "Focus for" section with the priorities for the period that follows. Every run looks ahead: it reads the calendar to the end of the next period (next week for a weekly report, the rest of today for a standup), your open Jira issues, and the open pull requests waiting on you. `--upcoming-days N` sets the window to the next N workdays. Nothing ahead counts hours.
- **Timesheets you confirm.** Hours are estimated from meetings, commit sessions, sent emails, and Jira worklogs, counted once where they overlap, rounded, and shown for your corrections. Nothing is final until you confirm, and confirmed hours are reused the next time.
- **Chat or file.** Chat by default. `.md`, `.html`, `.xlsx`, and `.csv` on request, with timestamped names, `--append` to add a row to an existing tracker (an `.xlsx` is backed up first), and saved target layouts that fill a spreadsheet's own columns.
- **Review as an email, then a draft in Outlook.** The `.html` output is the report as an email body, with inline styles, for you to review in a browser. When you approve it, the skill saves it as a draft in classic Outlook on Windows, from the account you set for that audience (or the one you pick when it is not clear), with your signature below the report and the recipients you give. It is only saved and opened on screen: nothing is ever sent.

```
/work-summary report last week for flairstech-manager
/work-summary timesheet last week for vigilix to D:\out\ts.xlsx
/work-summary standup
/work-summary configure
```

Setup is an interview that turns each answer into a `config.py` call. Every config field is in [`references/config.md`](skills/work-summary/references/config.md), and what each source reads is in [`references/sources.md`](skills/work-summary/references/sources.md).

## Install

### Claude Code (plugin)

```
/plugin marketplace add asm2025/essential-skills
/plugin install essential-skills@essential-skills
```

This installs every skill under `skills/` and registers the [Playwright MCP server](https://github.com/microsoft/playwright-mcp) (`npx @playwright/mcp@latest`, so Node.js must be installed). Run `/plugin marketplace update essential-skills` to get new versions.

If Playwright MCP is already registered another way (for example, the official `playwright` plugin), you will end up with two copies of the server. Keep this plugin's `playwright` server enabled and disable the other in `/mcp`: only this one turns on the storage tools that save and restore a sign-in. The skill still works on another Playwright server, minus saved sign-in. For headless, isolated, and own-Chrome modes and saved sign-in, see [browser modes](skills/document-website/references/browser-modes.md).

### Other agents

```
npx skills add asm2025/essential-skills
```

Or copy a skill's folder into your agent's skills directory, for example `~/.claude/skills/document-website/` (all projects) or `.claude/skills/document-website/` (one project) for Claude Code. The scripts are found relative to the skill's own folder, so any location works. Register the Playwright MCP server with your agent yourself.

### Where the skills end up

| Install method | Skill folder |
|---|---|
| Claude Code plugin | `~/.claude/plugins/cache/essential-skills/essential-skills/<version>/skills/<skill>/` |
| Manual copy, all projects | `~/.claude/skills/<skill>/` |
| Manual copy, one project | `<project>/.claude/skills/<skill>/` |
| `npx skills add` | Printed by the command; it depends on the agent you pick |

`~` is your home folder (`C:\Users\<you>` on Windows). `<version>` is the `version` in `.claude-plugin/plugin.json`, for example `1.0.0`; each update adds a new folder. You rarely need the path yourself: when a skill runs, Claude Code tells the agent the skill's base directory, and the scripts are found from there.

## Requirements

`document-website` needs Python 3 with the packages in [`skills/document-website/requirements.txt`](skills/document-website/requirements.txt): `Pillow` and `python-docx`. `python-docx` is needed for Word output, for `.pdf` made by Word or LibreOffice, and for `describe_docx.py`; it is not needed for `.md`, `.html`, or a `.pdf` made by Chrome. `Pillow` is needed by every script, including every `build_docx.py` run (it reads the style file). For `.pdf` output you also need one PDF engine installed: Word (Windows only), LibreOffice, or Chrome/Edge. No Python package is involved, and no PDF is made unless you ask for one. For Arabic, Hebrew, and other right-to-left marker text, also install `arabic-reshaper python-bidi` (not needed when Pillow is built with libraqm).

`md2clip` needs Python 3.10+ with the packages in [`skills/md2clip/requirements.txt`](skills/md2clip/requirements.txt): `markdown-it-py`, `mdit-py-plugins`, and `linkify-it-py`, all pure Python. On Linux it also needs `wl-clipboard` (Wayland) or `xclip` (X11) from your package manager.

`work-summary` needs Python 3.10+ with the packages in [`skills/work-summary/requirements.txt`](skills/work-summary/requirements.txt): `openpyxl`, `msal`, `msal-extensions`, `keyring`, `python-docx`, `tzlocal`, `markdown-it-py`, `mdit-py-plugins`, and `linkify-it-py` (the last three make the email HTML for `.html` output and Outlook drafts), plus `pywin32` and `tzdata` on Windows only (`pywin32` for classic Outlook over COM). It also needs `git` on the `PATH`, and optionally the GitHub CLI `gh` for pull requests and reviews. Microsoft Graph sign-in opens a browser window, and a client's IT admin may have to approve the app first: the skill includes an email template for that.

You do not have to install them in advance: the skill checks them before it starts and asks before installing anything missing. Packages must go into the Python the agent runs as `python` (Windows) or `python3` (macOS and Linux).

### With pip

```bash
python -m pip install -r <skill-folder>/requirements.txt
```

Use `python3` on macOS and Linux. `<skill-folder>` is from the table above, or `skills/document-website` in a clone of this repo.

### With uv

Keep the packages in their own virtual environment, and activate it before starting the agent, so the agent's `python` is the one from that environment.

Create it once:

```bash
uv venv ~/.venvs/essential-skills
```

Activate it, install the packages (`uv pip install` targets the active environment), and start the agent from the same terminal:

```bash
# macOS and Linux
source ~/.venvs/essential-skills/bin/activate
# Windows PowerShell
~\.venvs\essential-skills\Scripts\Activate.ps1
# Windows Git Bash
source ~/.venvs/essential-skills/Scripts/activate

uv pip install -r <skill-folder>/requirements.txt
claude
```

Next time, only activate it and start the agent. If you would rather install into your existing Python without a virtual environment, use `uv pip install --system -r <skill-folder>/requirements.txt`; on Linux distributions and Homebrew Python, which mark the system Python as externally managed, use the virtual environment instead.
