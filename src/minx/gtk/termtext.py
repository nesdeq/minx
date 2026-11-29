"""Command output applied to a text view: controls.TermFilter's operations, a carriage return rewriting the line."""

from __future__ import annotations

from collections.abc import Callable

from minx.controls import TermFilter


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
        # one insert per text op, whatever its line count: a text op holds no carriage return, so only its start can rewrite
        for op, text in ops:
            if op == "cr":
                self._rewrite = True
                continue
            if self._rewrite and not text.startswith("\n"):
                self._clear_line()  # a bare carriage return: what follows replaces the line
            self._rewrite = False
            self._insert(text)
