---
name: verify-md2clip
description: Prove that the md2clip skill's script works by running it the way the skill's workflow does. Converts fixture Markdown from a file, stdin, and the clipboard, writes HTML files and the real Windows clipboard, and checks the HTML, the CF_HTML offsets, images, and the macOS and Linux backends, saving evidence outside the repo. Use after changing anything under skills/md2clip/, or when asked to verify or smoke-test md2clip.
---

# Verify md2clip

The thing under test is `skills/md2clip/scripts/md2clip.py`, a CLI an agent runs while following `skills/md2clip/SKILL.md`. Verify by running that CLI with the documented flags; the only import-based check is `backends`, because the macOS and Linux tools do not exist on a Windows machine.

Harness: `.claude/skills/verify-md2clip/scripts/vmc.py` (called `vmc` below). Run every command from the repo root in Git Bash or another POSIX shell.

## Launch

```bash
VMC=.claude/skills/verify-md2clip/scripts/vmc.py
M=skills/md2clip/scripts/md2clip.py
eval "$(python "$VMC" setup | sed 's/^/export /')"   # sets PY and RUN
"$PY" "$VMC" doctor --run "$RUN" > "$RUN/evidence/doctor.txt"; cat "$RUN/evidence/doctor.txt"
"$PY" "$VMC" fixture --run "$RUN"
```

- `setup` creates `<tempdir>/verify-md2clip/venv` once (installs `skills/md2clip/requirements.txt` plus Pillow for the fixture images) and a fresh `RUN` with `work/` and `evidence/`.
- `doctor` must exit 0. A `FAIL` line means fix the environment first. It also checks that `skills/md2clip/scripts/mdhtml.py` and its work-summary copy `skills/work-summary/scripts/ws/mdhtml.py` are byte-identical (`ok    shared mdhtml.py`); if they differ, the `FAIL` line names both files: copy the md2clip file over the other.
- `fixture` copies `fixtures/*.md` into `$RUN/work/` (forced to LF), adds `basic-crlf.md`, the images under `shots/` (`wide.png` 1600x900, `small.jpg` 300x200, `anim.gif` 1000x500, `my shot é.png` 800x400, `portrait.jpg` stored 1600x900 with EXIF rotation, and truncated `trunc.gif`/`trunc.png`), and `images-abs.md` (an absolute native path and a `file:///` URL).

Use `"$PY"` for everything after `setup`. Never write inputs or outputs inside the repo.

## Drive and check

`vmc run --run "$RUN" --name <name> [--stdin FILE] [--stdout-file FILE] -- <cmd>` runs a command from the repo root and saves the command, exit code, stdout, and stderr to `evidence/<name>.txt`. `vmc check --run "$RUN" --name <check> --file <F>` prints `PASS` or `FAIL` and exits 0 or 1. On a CF_HTML file, every check except `cf-html` looks at the fragment only.

| Check | Run it on | Proves |
|---|---|---|
| `nested-list` | `-o` of `basic.md` | 2-space nested lists nest |
| `table-style` | same | table attributes, header color, kept `:-:` alignment, striping of the 2nd body row only |
| `checkboxes` | same | `☑ done`, `☐ todo`, no `<input>` |
| `extras` | same | strikethrough, bare URL link, file names (`SKILL.md`, `setup.py`) left as text, raw HTML, non-ASCII text, Calibri |
| `no-breaks` / `breaks` | without / with `--breaks` | single line breaks |
| `no-cr` | CRLF input | no carriage return reaches the HTML |
| `img-embed` | `-o` of `images.md` | local PNG, JPEG, GIF embedded as `data:` URLs |
| `img-warn` | the `run` evidence `.txt` of that `-o` | exactly `WARNING: image not found: shots/missing.png` and `... shots/missing one.png` (decoded), exit 0 |
| `img-extra` | `--dry-run` of `images.md` | truncated GIF/PNG headers keep the image unsized (no crash), single-quoted and unquoted raw `src` rewritten, `width=` inside alt text does not block the cap, EXIF-rotated JPEG sized upright (720x1280), raw `<a title="x>y">` intact, single-quoted table `style` merged |
| `img-file-url` | `-o` of `images-abs.md` | an absolute native path and a `file:///` URL both embedded |
| `img-unreadable` | no file (run after `fixture`) | an image that exists but cannot be read gives `WARNING: image not readable`, keeps its `src`, and the other images still embed |
| `no-width` | `-o --img-width 0` of `images.md` | only the raw `width="100"` remains |
| `img-link` | `--dry-run` of `images.md` | `file:///` links, 720-wide caps (heights 405 and 360), small image unsized, encoded and angle-bracket paths agree, remote and missing srcs untouched, raw `<img width>` kept |
| `cf-html` (`--text "é — ✓ 😀 مرحبا"`) | `--dry-run` stdout or a `clip-dump` `.cfhtml` | Windows CF_HTML offsets land on their markers, UTF-8 fragment intact |
| `backends` | no file | macOS `osascript -` with hex data (2 MB still on stdin), `pbpaste`; Linux `wl-copy`/`wl-paste` on Wayland, `xclip` on X11 with output not captured, a clear error when neither exists |

Typical runs:

```bash
"$PY" "$VMC" run --run "$RUN" --name o-basic -- "$PY" $M "$RUN/work/basic.md" -o "$RUN/evidence/basic.html"
"$PY" "$VMC" run --run "$RUN" --name o-crlf --stdin "$RUN/work/basic-crlf.md" -- "$PY" -X utf8=0 $M --breaks -o "$RUN/evidence/basic-crlf.html"
"$PY" "$VMC" run --run "$RUN" --name dry-images --stdout-file "$RUN/evidence/dry-images.cfhtml" -- "$PY" $M "$RUN/work/images.md" --dry-run
```

The `-X utf8=0` run proves stdin is read as UTF-8 even when Python's default encoding is not.

Negative paths: empty stdin (`run` without `--stdin`) exits 1; `basic.md --clip` exits 2; `basic.md -o basic.md` (also with different letter case on Windows) exits 2 and leaves `basic.md` unchanged. `-` as the file reads stdin.

PowerShell stdin: a UTF-8 `.ps1` with a BOM that sets `$OutputEncoding = [Text.UTF8Encoding]::new($false)` and pipes a here-string with `Café ✓ مرحبا` to `md2clip.py -o`, run with both `powershell.exe` (5.1) and `pwsh` (7), keeps the text. Without the `$OutputEncoding` line, 5.1 turns it into `?`.

## Windows clipboard round trip

The harness has its own `ctypes` reader and writer. Save the user's clipboard text first and restore it at the end, even after a failure:

```bash
"$PY" "$VMC" clip-save --run "$RUN"
"$PY" "$VMC" run --run "$RUN" --name clip-file -- "$PY" $M "$RUN/work/basic.md"
"$PY" "$VMC" clip-dump --run "$RUN" --name after-file      # evidence/after-file.cfhtml and .txt
"$PY" "$VMC" check --run "$RUN" --name cf-html --file "$RUN/evidence/after-file.cfhtml" --text "é — ✓ 😀 مرحبا"
cmp "$RUN/evidence/after-file.txt" "$RUN/work/basic-crlf.md"  # the plain-text fallback is the Markdown, CRLF
"$PY" "$VMC" clip-set-text --run "$RUN" --text-file "$RUN/work/basic-crlf.md" --nul
"$PY" "$VMC" run --run "$RUN" --name clip-clip -- "$PY" $M --clip --breaks
"$PY" "$VMC" clip-dump --run "$RUN" --name after-clip      # then cf-html, breaks, no-cr, extras on it
"$PY" "$VMC" clip-restore --run "$RUN"
```

Also prove that a whitespace-only clipboard with `--clip` exits 1 and leaves the clipboard text unchanged (`clip-set-text`, run, `clip-dump`, compare).

`clip-restore` deletes the saved copy once it is back on the clipboard, and `cleanup` refuses to run while a saved copy is still waiting, so the user's text is never deleted unrestored. In a script, restore in a trap and again before `cleanup`.

Pasting into real apps, and the real macOS and Linux clipboards, are human checks: see `docs/plans/2. Md2clip-verification.md`.

## Evidence and cleanup

Everything lives in `$RUN/evidence/`. Report the `RUN` path, the HEAD from `doctor`, and the checks that passed. When a script changes, prove the changed path and at least one unchanged path.

```bash
"$PY" "$VMC" cleanup --run "$RUN"          # deletes $RUN/work, keeps evidence
"$PY" "$VMC" cleanup --run "$RUN" --venv   # also deletes the shared venv
```

Keep this skill in sync with the script: a new flag, Markdown feature, or image rule gets a fixture line and a check here in the same change.
