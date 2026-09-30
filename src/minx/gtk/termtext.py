"""Command output made fit for a text view: escapes dropped, carriage returns rewriting the line."""

from __future__ import annotations

import re
from collections.abc import Callable

# CSI, the string commands (OSC DCS SOS PM APC) through their terminator within the line, and the short escapes
_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b[\]PX^_][^\n]*?(?:\x07|\x1b\\)"
    r"|\x1b[ -/]*[0-OQ-WYZ\\`a-~]"
)
# what an escape cut off by the end of a chunk can still grow into; a line break ends a string command's claim, so its text shows
_PARTIAL_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|[\]PX^_][^\n]*|[ -/]*)")
# minx's ui.strip_controls set, in escapes so this source cannot be reordered either
_CONTROL_RE = re.compile(
    "[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f"
    "\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u2069\\u2028\\u2029]"
)
_RETURN_RE = re.compile(r"(\r\n|\r)")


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
            text = _CONTROL_RE.sub("", part)
            if text:
                ops.append(("text", text))
    return ops


class TermFilter:
    """Streaming filter turning output chunks into ("text", s) and ("cr", "") operations."""

    def __init__(self) -> None:
        self._hold = ""

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        data, self._hold = _split_unfinished(self._hold + chunk)
        return _operations(data)

    def finish(self) -> list[tuple[str, str]]:
        held, self._hold = self._hold, ""
        return _operations(held)


class TermText:
    """Applies filtered output through insert and clear_line callbacks."""

    def __init__(self, insert: Callable[[str], None], clear_line: Callable[[], None]) -> None:
        self._filter = TermFilter()
        self._insert = insert
        self._clear_line = clear_line
        self._rewrite = False

    def feed(self, chunk: str) -> None:
        self._apply(self._filter.feed(chunk))

    def finish(self) -> None:
        self._apply(self._filter.finish())

    def _apply(self, ops: list[tuple[str, str]]) -> None:
        for op, text in ops:
            if op == "cr":
                self._rewrite = True
                continue
            for index, piece in enumerate(text.split("\n")):
                if index:
                    self._insert("\n")
                    self._rewrite = False
                if not piece:
                    continue
                if self._rewrite:
                    self._clear_line()  # a bare carriage return: what follows replaces the line
                    self._rewrite = False
                self._insert(piece)
