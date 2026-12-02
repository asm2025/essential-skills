---
name: md2clip
description: Converts Markdown to styled HTML and copies it to the clipboard, ready to paste as formatted text into Outlook, Word, Teams, Gmail, or any rich-text app; or writes it to an HTML file. Use when asked to copy an answer, part of one, or a Markdown file as rich text or HTML, to put formatted text on the clipboard, or to convert Markdown to HTML.
---

# md2clip

`<skill-dir>/scripts/md2clip.py` turns Markdown into HTML with inline styles (Calibri 11pt, blue table headers, striped rows, styled headings, code, quotes, and links). Inline styles are what survive a paste into Outlook and Word, whose renderer ignores `<style>` blocks. The conversion happens in memory: by default nothing is written to disk.

`<skill-dir>` is the folder holding this file. Run the script with `python` on Windows and `python3` on macOS and Linux.

## Workflow

### 1  Pick the source

| The user... | Source | Command shape |
|---|---|---|
| named a Markdown file | the file | `md2clip.py notes.md` |
| says they copied the text | the clipboard | `md2clip.py --clip` |
| said neither | your own answer, or the part of it they pointed at | stdin, from a quoted heredoc |

For your own answer, pass the Markdown exactly as you wrote it on stdin, quoted so the shell leaves `$`, backticks, and backslashes alone. Stdin keeps the user's clipboard intact until the result lands on it, and needs no temp file.

Bash, zsh, Git Bash: a heredoc with a quoted delimiter.

```bash
python <skill-dir>/scripts/md2clip.py <<'MD'
## Summary

| Item | Status |
|---|---|
| Build | Done |
MD
```

PowerShell: a single-quoted here-string, with the closing `'@` at the start of its line. Set `$OutputEncoding` first: Windows PowerShell 5.1 otherwise pipes non-ASCII text as `?` (PowerShell 7 already uses UTF-8, and the line is harmless there).

```powershell
$OutputEncoding = [Text.UTF8Encoding]::new($false)
@'
## Summary

| Item | Status |
|---|---|
| Build | Done |
'@ | python <skill-dir>/scripts/md2clip.py
```

`-` as the file also means stdin.

### 2  Pick the destination

- **The clipboard** (default). The HTML goes on the clipboard together with the original Markdown as plain text (Windows and macOS), so pasting into a plain-text app still works.
- **A file**, only when the user asks for one: add `-o <path>.html`. The file is a complete HTML document with local images embedded, and the clipboard is not touched.

### 3  Pick the options

- `--breaks` turns each single line break into a line break in the output. Use it for chat-style text where every line should stay a line. Leave it off for Markdown files and wrapped paragraphs.
- `--img-width N` scales local images wider than `N` pixels down to `N` (default `720`, `0` keeps the original size).

### 4  Run it and report

Relay the `OK:` line, and each `WARNING:` line, to the user. Then tell them to paste with Ctrl+V (Cmd+V on macOS). If the paste comes out as plain text in Outlook, the message is in plain-text mode: Format Text → HTML.

| Exit | Meaning |
|---|---|
| `0` | Done. `WARNING: image not found: <src>` or `WARNING: image not readable: <src>` lines may follow; the image keeps its original path. |
| `1` | Input, image, or clipboard problem: the file is missing, the input is empty or not UTF-8, the clipboard has no text (`--clip`), the clipboard is busy (retry once), or no clipboard tool is installed (Linux). The message says which. |
| `2` | Bad options: a file and `--clip`, `--dry-run` and `-o`, a negative `--img-width`, or `-o` naming the input file. |

`--dry-run` prints the clipboard payload instead of writing it (CF_HTML on Windows, an HTML document elsewhere). It is for testing.

## Images

- **Clipboard:** a local image (a relative or absolute path, or a `file:///` URL; in Markdown or in a raw `<img>` tag) becomes an absolute `file:///` link, resolved against the Markdown file's folder (the current folder for stdin and `--clip`). Outlook and Word fetch and embed linked images when the HTML is pasted. Web image URLs stay as they are and are fetched the same way.
- **File (`-o`):** local images are embedded in the HTML, so the file can be moved or attached on its own. Web image URLs stay links.
- **Size:** PNG, JPEG (upright, following its EXIF rotation), and GIF images wider than `--img-width` get a width and height. An image whose `<img>` tag already sets a size, or whose header cannot be read, keeps its own size.

## Supported Markdown

CommonMark plus tables (with `:--`/`:-:`/`--:` alignment), `~~strikethrough~~`, bare URLs with a scheme (`https://...`) as links (file names such as `notes.md` stay text), task lists (`- [x]` renders as ☑, `- [ ]` as ☐, because rich-text apps drop real checkboxes), and raw HTML. Nested lists work with 2-space or 4-space indents.

## Dependencies

| Package | Purpose |
|---|---|
| `markdown-it-py` | Markdown parser |
| `mdit-py-plugins` | Task lists |
| `linkify-it-py` | Bare URLs as links |
| `wl-clipboard` or `xclip` (Linux only, not Python) | Clipboard access on Wayland or X11. Windows and macOS need nothing extra. |

The script checks its imports and exits `1` with `ERROR: <package> is not installed. Run: python -m pip install -r <requirements.txt>`. Tell the user which package is missing and ask before installing it, with the same interpreter that runs the script:

```bash
python -m pip install -r <skill-dir>/requirements.txt
```

If pip refuses with `externally-managed-environment`, ask the user whether to install with `--user` or into a virtual environment, and run the script with that environment's interpreter.
