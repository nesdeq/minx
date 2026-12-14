"""The characters and escapes stripped from untrusted text and command output, one set for the harness and the windows alike."""

from __future__ import annotations

import re

# C0 but \t and \n, DEL, C1 (read as CSI from UTF-8), the bidi controls (Trojan Source, CVE-2021-42574) and the line and paragraph separators, as escapes so this source cannot be reordered
CONTROL_RE = re.compile(
    "[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f"
    "\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069\\u2028\\u2029]"
)

# CSI, the string commands (OSC DCS SOS PM APC) through their terminator within the line, and the short escapes
_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b[\]PX^_][^\n]*?(?:\x07|\x1b\\)"
    r"|\x1b[ -/]*[0-OQ-WYZ\\`a-~]"
)
# what an escape cut off by the end of a chunk can still grow into; a line break ends a string command's claim, so its text shows
_PARTIAL_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|[\]PX^_][^\n]*|[ -/]*)")
_RETURN_RE = re.compile(r"(\r\n|\r)")
# how a string command opens, and what ends one: its terminator, or the line break that ends its claim
_STRING_OPEN_RE = re.compile(r"\x1b[\]PX^_]")
_STRING_END_RE = re.compile(r"[\x07\n]|\x1b\\")


def _split_unfinished(data: str) -> tuple[str, str]:
    """(ready text, held tail) where the tail starts at the first escape still growing."""
    position = 0
    while (start := data.find("\x1b", position)) >= 0:
        complete = _ESCAPE_RE.match(data, start)
        if complete:
            position = complete.end()
        elif _PARTIAL_RE.fullmatch(data, start):
            return data[:start], data[start:]
        else:
            position = start + 1
    return data, ""


def _operations(data: str) -> list[tuple[str, str]]:
    ops: list[tuple[str, str]] = []
    for part in _RETURN_RE.split(_ESCAPE_RE.sub("", data)):
        if part == "\r\n":
            ops.append(("text", "\n"))
        elif part == "\r":
            ops.append(("cr", ""))
        elif part:
            text = CONTROL_RE.sub("", part)
            if text:
                ops.append(("text", text))
    return ops


class TermFilter:
    """Streaming filter turning command output chunks into ("text", s) and ("cr", "") operations, every escape and control gone."""

    def __init__(self) -> None:
        self._hold: list[str] = []  # the unfinished tail, in the chunks it arrived in

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        # a held string command only grows until its end arrives, so a chunk bringing none is not scanned again; the last held character may be the ESC of a terminator
        if chunk and self._hold and _STRING_OPEN_RE.match(self._hold[0]) and not _STRING_END_RE.search(self._hold[-1][-1:] + chunk):
            self._hold.append(chunk)
            return []
        data, held = _split_unfinished("".join(self._hold) + chunk)
        self._hold = [held] if held else []
        return _operations(data)

    def finish(self) -> list[tuple[str, str]]:
        held, self._hold = "".join(self._hold), []
        return _operations(held)


def terminal_text(ops: list[tuple[str, str]]) -> str:
    """Filtered operations as a terminal shows them: a carriage return stays one, so a progress line rewrites in place."""
    return "".join("\r" if op == "cr" else text for op, text in ops)
