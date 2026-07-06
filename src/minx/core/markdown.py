"""Incremental markdown-to-ANSI rendering for streamed responses.

Basic constructs, chosen for terminal readability while preserving
token-level streaming: **bold**, *italic*, `code`, # headers, - bullets,
> quotes, and ``` fences (dim, contents verbatim). Inline styles reset at
every newline so a missed closing marker can never bleed across lines.
With colors disabled the stream passes through untouched.

feed() may hold back a small ambiguous tail (an unfinished line prefix or
a trailing marker split across deltas); flush() releases it and resets.
"""

from __future__ import annotations

import re

from minx import ui

# Longest recognized line prefix is "###### " (7 chars); one char of slack
# lets the bullet/quote patterns resolve without waiting for a full line.
_PREFIX_WINDOW = 8

_HEADER_RE = re.compile(r"^(#{1,6}) ")
_BULLET_RE = re.compile(r"^( {0,4})([-*]) ")
_QUOTE_RE = re.compile(r"^> ?")


class MarkdownStream:
    """Feeds streamed text through a small renderer state machine."""

    def __init__(self, color: bool) -> None:
        self.color = color
        self._buf = ""
        self._line_start = True
        self._fence = False
        self._fence_header = False
        self._bold = False
        self._italic = False
        self._code = False
        self._header = False
        self._quote = False
        self._prev = "\n"  # last visible character emitted

    def feed(self, chunk: str) -> str:
        if not self.color:
            return chunk
        self._buf += chunk
        return self._drain(final=False)

    def flush(self) -> str:
        """Emits any held tail, closes open styles, resets for the next message."""
        if not self.color:
            return ""
        out = self._drain(final=True)
        if self._any_style():
            out += ui.RESET
        self.__init__(self.color)
        return out

    def _any_style(self) -> bool:
        return (
            self._bold
            or self._italic
            or self._code
            or self._header
            or self._quote
            or self._fence
            or self._fence_header
        )

    def _style(self) -> str:
        """ANSI for the current flag set; emitted after a reset on changes."""
        if self._fence or self._fence_header:
            return ui.DIM
        codes = ""
        if self._header:
            codes += ui.BOLD + ui.CYAN
        if self._quote:
            codes += ui.DIM + ui.ITALIC
        if self._code:
            codes += ui.CYAN
        if self._bold:
            codes += ui.BOLD
        if self._italic:
            codes += ui.ITALIC
        return codes

    def _restyle(self) -> str:
        return ui.RESET + self._style()

    def _drain(self, final: bool) -> str:
        out: list[str] = []
        while self._buf:
            if self._line_start:
                consumed = self._classify_line_start(out, final)
                if consumed is None:
                    break  # need more input to classify this line
                continue
            if not self._consume_inline(out, final):
                break
        return "".join(out)

    def _classify_line_start(self, out: list[str], final: bool):
        """Handles constructs that only exist at column 0; returns None to wait."""
        buf = self._buf
        if self._fence:
            # only the closing fence matters inside a code block
            if buf.startswith("```"):
                self._buf = buf[3:]
                self._fence = False
                self._fence_header = True  # style the rest of the marker line
                out.append(self._restyle() + "```")
                self._line_start = False
                return True
            if "```".startswith(buf) and not final:
                return None
            self._line_start = False
            return True
        window = buf[:_PREFIX_WINDOW]
        complete = len(buf) >= _PREFIX_WINDOW or "\n" in buf or final
        if buf.startswith("```"):
            self._fence = True
            self._fence_header = True
            self._buf = buf[3:]
            out.append(self._restyle() + "```")
            self._line_start = False
            return True
        match = _HEADER_RE.match(window)
        if match:
            self._header = True
            self._buf = buf[match.end():]
            out.append(self._restyle())
            self._line_start = False
            return True
        match = _BULLET_RE.match(window)
        if match:
            self._buf = buf[match.end():]
            out.append(f"{match.group(1)}• ")
            self._line_start = False
            return True
        match = _QUOTE_RE.match(window)
        if match and (len(buf) > 1 or final):
            self._quote = True
            self._buf = buf[match.end():]
            out.append(self._restyle() + "│ ")
            self._line_start = False
            return True
        # could a longer window still turn into one of the above?
        if not complete and (
            "```".startswith(window)
            or re.fullmatch(r"#{1,6}", window)
            or re.fullmatch(r" {0,4}[-*]?", window)
            or window == ">"  # wait to see if a space follows before committing
        ):
            return None
        self._line_start = False
        return True

    def _consume_inline(self, out: list[str], final: bool) -> bool:
        """Emits until the line ends or lookahead runs dry; False means wait."""
        buf = self._buf
        i = 0
        while i < len(buf):
            ch = buf[i]
            if ch == "\n":
                if self._any_style() and not self._fence:
                    out.append(ui.RESET)
                self._bold = self._italic = self._code = False
                self._header = self._quote = self._fence_header = False
                out.append("\n")
                if self._fence:
                    out.append(self._style())
                self._prev = "\n"
                self._line_start = True
                self._buf = buf[i + 1:]
                return True
            if self._fence or self._fence_header:
                out.append(ch)
                self._prev = ch
                i += 1
                continue
            if ch == "`":
                self._code = not self._code
                out.append(self._restyle())
                i += 1
                continue
            if ch == "*" and not self._code:
                if i + 1 >= len(buf) and not final:
                    self._buf = buf[i:]
                    return False  # might be the first half of **
                if buf[i + 1: i + 2] == "*":
                    self._bold = not self._bold
                    out.append(self._restyle())
                    i += 2
                    continue
                nxt = buf[i + 1: i + 2]
                if not self._italic and nxt and not nxt.isspace() and (
                    self._prev.isspace() or self._prev in "([{'\"-"
                ):
                    self._italic = True
                    out.append(self._restyle())
                    i += 1
                    continue
                if self._italic and not self._prev.isspace():
                    self._italic = False
                    out.append(self._restyle())
                    i += 1
                    continue
                out.append(ch)
                self._prev = ch
                i += 1
                continue
            out.append(ch)
            self._prev = ch
            i += 1
        self._buf = ""
        return True
