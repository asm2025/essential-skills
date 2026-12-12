"""Plain text out of WebVTT and SubRip transcripts.

Pure text handling with no third-party imports: the Graph reader (Teams transcripts) and the
transcript folder reader both use it, and neither may need `msal` to do so.

Both functions return `(text, speakers)`: the spoken text as one line per speaker turn
(`Name: what they said`, consecutive cues by one speaker joined), and the speakers in order of
first appearance, each once. `last_cue_end` reads the end of the last cue from the raw text, which
dates the end of a meeting from its transcript.
"""

import html
import re
from datetime import timedelta

_TIME = r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,9}))?"
_TIMING_RE = re.compile(rf"^\s*{_TIME}\s*-->\s*{_TIME}")
_END_RE = re.compile(rf"-->\s*{_TIME}")
_VOICE_RE = re.compile(r"<v(?:\.[^\s>]*)*\s+([^>]*)>(.*?)(?:</v>|(?=<v[\s.>])|$)", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]*>")
_SRT_SPEAKER_RE = re.compile(r"^\s*([^\W\d_][\w.'’-]*(?: [\w.'’-]+){0,3}):\s+\S")


def _clean(text: str) -> str:
    """The cue text without markup, entities decoded, whitespace collapsed."""
    return " ".join(html.unescape(_TAG_RE.sub("", text)).split())


def _turns(payload: str) -> list[tuple[str | None, str]]:
    """`(speaker, text)` runs of one cue's payload: one per `<v Name>` span, or one unnamed run."""
    runs: list[tuple[str | None, str]] = []
    position = 0
    for match in _VOICE_RE.finditer(payload):
        before = _clean(payload[position:match.start()])
        if before:
            runs.append((None, before))
        name = " ".join(html.unescape(match.group(1)).split()) or None
        text = _clean(match.group(2))
        if text:
            runs.append((name, text))
        position = match.end()
    rest = _clean(payload[position:])
    if rest:
        runs.append((None, rest))
    return runs


def _join(turns: list[tuple[str | None, str]]) -> tuple[str, list[str]]:
    """The text lines of the turns (consecutive turns by one speaker joined) and the speakers."""
    merged: list[list] = []
    speakers: dict[str, None] = {}
    for speaker, text in turns:
        if speaker:
            speakers.setdefault(speaker, None)
        if merged and merged[-1][0] == speaker:
            merged[-1][1] += " " + text
        else:
            merged.append([speaker, text])
    lines = [f"{speaker}: {text}" if speaker else text for speaker, text in merged]
    return "\n".join(lines), list(speakers)


def _blocks(text: str) -> list[list[str]]:
    """The blank-line separated blocks of a subtitle file, each as its lines."""
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _cues(text: str) -> list[str]:
    """The payload of every cue (the lines after its timing line), joined by newlines."""
    payloads = []
    for block in _blocks(text):
        for index, line in enumerate(block):
            if _TIMING_RE.match(line):
                payloads.append("\n".join(block[index + 1:]))
                break
    return payloads


def vtt_to_text(vtt: str) -> tuple[str, list[str]]:
    """Text and speakers of a WebVTT transcript (Teams writes the speaker as `<v Name>`).

    The header, `NOTE`, `STYLE`, and `REGION` blocks, cue ids, timings, and markup are dropped.
    """
    turns: list[tuple[str | None, str]] = []
    for payload in _cues(vtt):
        turns.extend(_turns(payload))
    return _join(turns)


def srt_to_text(srt: str) -> tuple[str, list[str]]:
    """Text and speakers of a SubRip transcript.

    Speakers come from `<v Name>` tags, or from a `Name: ` prefix that starts at least two cues
    (a single prefix may just be a sentence such as `Note: ...`).
    """
    payloads = _cues(srt)
    prefixes: dict[str, int] = {}
    for payload in payloads:
        match = _SRT_SPEAKER_RE.match(_clean(payload))
        if match:
            prefixes[match.group(1)] = prefixes.get(match.group(1), 0) + 1
    named = {name for name, count in prefixes.items() if count >= 2}
    turns: list[tuple[str | None, str]] = []
    for payload in payloads:
        for speaker, text in _turns(payload):
            if speaker is None:
                match = _SRT_SPEAKER_RE.match(text)
                if match and match.group(1) in named:
                    speaker, text = match.group(1), text[match.end(1) + 1:].strip()
            turns.append((speaker, text))
    return _join(turns)


def last_cue_end(text: str) -> timedelta | None:
    """The end time of the last cue of a WebVTT or SubRip text, or None when it has no cues."""
    latest: timedelta | None = None
    for line in text.splitlines():
        if _TIMING_RE.match(line):
            match = _END_RE.search(line)
            hours, minutes, seconds, fraction = match.groups()
            end = timedelta(
                hours=int(hours or 0),
                minutes=int(minutes),
                seconds=int(seconds),
                microseconds=int((fraction or "0")[:6].ljust(6, "0")),
            )
            if latest is None or end > latest:
                latest = end
    return latest
