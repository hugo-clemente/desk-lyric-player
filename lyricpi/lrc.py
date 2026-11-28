"""LRC parsing: `[mm:ss.xx] text` lines into time-sorted LyricLines."""

from __future__ import annotations

import re

from .state import LyricLine

_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
# Enhanced LRC carries per-word stamps like <00:12.34>; we only sync per line.
_WORD_STAMP = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")


def _to_ms(minutes: str, seconds: str, fraction: str | None) -> int:
    ms = (int(minutes) * 60 + int(seconds)) * 1000
    if fraction:
        # "5" = tenths, "50" = hundredths, "500" = thousandths.
        ms += int(fraction.ljust(3, "0"))
    return ms


def parse_lrc(text: str) -> tuple[LyricLine, ...]:
    timed: list[tuple[int, int, str]] = []
    for order, raw in enumerate(text.splitlines()):
        line = raw.strip()
        stamps: list[int] = []
        while m := _STAMP.match(line):
            stamps.append(_to_ms(*m.groups()))
            line = line[m.end():].lstrip()
        if not stamps:
            continue  # metadata like [ar:...] or stray text
        words = " ".join(_WORD_STAMP.sub("", line).split())
        for t in stamps:
            timed.append((t, order, words))
    timed.sort()
    return tuple(LyricLine(t_ms=t, text=words) for t, _, words in timed)


def parse_plain(text: str) -> tuple[LyricLine, ...]:
    lines = [ln.strip() for ln in text.strip().splitlines()]
    return tuple(LyricLine(t_ms=None, text=ln) for ln in lines)
