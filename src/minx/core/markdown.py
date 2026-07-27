"""Incremental markdown-to-ANSI rendering for streamed responses.

Basic constructs, chosen for terminal readability while preserving
token-level streaming: **bold**, *italic*, `code`, [label](url) rendered as
the label alone (the url is dropped, since web sources are listed separately),
# headers, - bullets, > quotes, ``` fences (dim, contents verbatim), and
| tables (rows buffer until the block ends, then render as aligned columns:
bold header, dim rule and borders; cells split on raw '|').
Inline styles reset at every newline so a missed closing marker can never bleed
across lines. Input is stripped of control bytes (terminal-injection guard,
ui.strip_controls) in every mode; with colors disabled the stream otherwise
passes through untouched.

Given a wrap width, long lines are word-wrapped and continuation lines hang
under a bullet's or quote's content (or under a plain line's own indent); code
fences and tables are never wrapped. The wrapped output depends only on the
text, not on how it is split into feed() chunks.

feed() may hold back a small ambiguous tail (an unfinished line prefix, a
trailing marker or link split across deltas, a table's rows until the block
ends, or the final word when wrapping); flush() releases it and resets.
"""

from __future__ import annotations

import re

from minx import ui

_FENCE = "```"

# The longest recognized line prefix, plus one char of slack so the bullet and
# quote patterns resolve without waiting for a full line.
_PREFIX_WINDOW = len("###### ") + 1

_HEADER_RE = re.compile(r"^(#{1,6}) ")
_BULLET_RE = re.compile(r"^( {0,4})([-*]) ")
_QUOTE_RE = re.compile(r"^> ?")
_TABLE_RE = re.compile(r"^ {0,3}\|")
_SEP_CELL_RE = re.compile(r":?-+:?")  # one separator-row cell, e.g. ---, :--:, --:
_ANSI_RE = re.compile(r"\033\[[0-9;]*m")

# OpenAI citation tokens (\ue200 opens, \ue201 closes) render invisibly; drop the span
_CITE_OPEN, _CITE_CLOSE = "", ""
_CITE_MARKS = re.compile(r"[-]")  # open, close, and the source separator between them


def _split_row(line: str) -> list[str]:
    """Cells of one |-row: outer pipes dropped, split on raw '|' (escaped and
    code-span pipes are not special-cased; models do not emit them)."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(_SEP_CELL_RE.fullmatch(cell) for cell in cells)


def _alignment(cell: str) -> str:
    if cell.startswith(":") and cell.endswith(":"):
        return "center"
    if cell.endswith(":"):
        return "right"
    return "left"


def _visible_len(text: str) -> int:
    return len(_ANSI_RE.sub("", text))

# Link capture phases.
_LINK_NONE, _LINK_LABEL, _LINK_URL = 0, 1, 2


class MarkdownStream:
    """Feeds streamed text through a small renderer state machine."""

    def __init__(self, color: bool, width: int | None = None) -> None:
        self.color = color
        self.width = width if (width and width > 0) else None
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
        # link capture: [label](url) collapses to label, the url is dropped
        self._link = _LINK_NONE
        self._link_label = ""
        self._url_depth = 0
        # table capture: raw |-rows buffered until the block ends
        self._table: list[str] | None = None
        # citation capture: a split \ue200…\ue201 token held until it closes
        self._cite_hold = ""
        # wrapping: current visible column, the continuation indent for this
        # line, whether we are still consuming a plain line's leading indent,
        # and the not-yet-placed trailing word (raw text, its visible width)
        self._col = 0
        self._hang = ""
        self._at_indent = False
        self._word = ""
        self._wordw = 0

    def feed(self, chunk: str) -> str:
        # untrusted model text: strip control bytes, then drop citation tokens
        chunk = self._decite(ui.strip_controls(chunk))
        if not self.color:
            return chunk
        self._buf += chunk
        return self._drain(final=False)

    def _decite(self, text: str) -> str:
        """Strip citation tokens, holding a split \ue200…\ue201 span until it closes."""
        text = self._cite_hold + text
        self._cite_hold = ""
        out: list[str] = []
        while True:
            open_at = text.find(_CITE_OPEN)
            if open_at < 0:
                out.append(text)
                break
            out.append(text[:open_at])
            close_at = text.find(_CITE_CLOSE, open_at)
            if close_at < 0:
                self._cite_hold = text[open_at:]
                break
            text = text[close_at + 1:]
        return "".join(out)

    def _release_cite_hold(self) -> str:
        """An unclosed citation span is text, not a token: strip the delimiters
        and keep the words. Holding it silently would swallow every later chunk
        of the message, since _decite prepends the hold to each one."""
        held = self._cite_hold
        self._cite_hold = ""
        return _CITE_MARKS.sub("", held)

    def flush(self) -> str:
        """Emits any held tail, closes open styles, resets for the next message."""
        held = self._release_cite_hold()
        if not self.color:
            return held
        out: list[str] = [self._drain(final=True)]
        if held:
            self._buf = held
            out.append(self._drain(final=True))
        if self._table is not None:  # the stream ended inside a table
            self._emit_table(out)
        if self._link == _LINK_LABEL:  # dangling "[label" was never a link
            self._emit_plain(out, "[" + self._link_label)
        elif self._link == _LINK_URL:  # dangling "[label](url" without its close
            self._emit_plain(out, self._link_label)
        self._flush_word(out)
        if self._any_style():
            out.append(ui.RESET)
        MarkdownStream.__init__(self, self.color, self.width)  # reset for the next message
        return "".join(out)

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

    # -- output: visible text and zero-width ANSI, routed through the wrapper --

    def _emit_char(self, out: list[str], ch: str) -> None:
        """A single visible character."""
        self._prev = ch
        if self.width is None:
            out.append(ch)
        else:
            self._word += ch
            self._wordw += 1

    def _emit_ansi(self, out: list[str], seq: str) -> None:
        """A zero-width styling sequence; travels with the current word."""
        if self.width is None:
            out.append(seq)
        else:
            self._word += seq

    def _emit_space(self, out: list[str]) -> None:
        """A space is a wrap point: place the pending word, then the space."""
        self._prev = " "
        if self.width is None:
            out.append(" ")
            return
        self._flush_word(out)
        # Place the separator space only when it fits: past a freshly wrapped
        # line's hang indent, and strictly inside the width. At the width edge
        # the next word wraps regardless, so the space would only overflow the
        # line by one trailing column.
        if len(self._hang) < self._col < self.width:
            out.append(" ")
            self._col += 1

    def _emit_plain(self, out: list[str], text: str) -> None:
        for ch in text:
            self._emit_space(out) if ch == " " else self._emit_char(out, ch)

    def _flush_word(self, out: list[str]) -> None:
        if not self._word:
            return
        if (
            self.width is not None
            and not (self._fence or self._fence_header)
            and self._col > len(self._hang)
            and self._col + self._wordw > self.width
        ):
            out.append("\n" + self._hang)
            self._col = len(self._hang)
        out.append(self._word)
        self._col += self._wordw
        self._word = ""
        self._wordw = 0

    # -- the render loop --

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

    def _start_line(self, col: int, hang: str, at_indent: bool = False) -> None:
        self._col = col
        self._hang = hang
        self._at_indent = at_indent
        self._line_start = False

    def _classify_line_start(self, out: list[str], final: bool):
        """Handles constructs that only exist at column 0; returns None to wait."""
        buf = self._buf
        if self._fence:
            # only the closing fence matters inside a code block
            if buf.startswith(_FENCE):
                self._buf = buf[len(_FENCE):]
                self._fence = False
                self._fence_header = True  # style the rest of the marker line
                out.append(self._restyle() + _FENCE)
                self._start_line(len(_FENCE), "")
                return True
            if _FENCE.startswith(buf) and not final:
                return None
            self._start_line(0, "")
            return True
        window = buf[:_PREFIX_WINDOW]
        complete = len(buf) >= _PREFIX_WINDOW or "\n" in buf or final
        if self._table is not None:
            if _TABLE_RE.match(window):
                return self._capture_table_row(self._table, final)
            if not complete and not window.strip():
                return None  # spaces so far; a '|' may still continue the table
            self._emit_table(out)
            return True  # table closed; reclassify this line from scratch
        if buf.startswith(_FENCE):
            self._fence = True
            self._fence_header = True
            self._buf = buf[len(_FENCE):]
            out.append(self._restyle() + _FENCE)
            self._start_line(len(_FENCE), "")
            return True
        match = _HEADER_RE.match(window)
        if match:
            self._header = True
            self._buf = buf[match.end():]
            out.append(self._restyle())
            self._start_line(0, "")
            return True
        match = _BULLET_RE.match(window)
        if match:
            self._buf = buf[match.end():]
            out.append(f"{match.group(1)}• ")
            indent = len(match.group(1)) + 2  # align continuations under the text
            self._start_line(indent, " " * indent)
            return True
        match = _QUOTE_RE.match(window)
        if match and (len(buf) > 1 or final):
            self._quote = True
            self._buf = buf[match.end():]
            out.append(self._restyle() + "│ ")
            self._start_line(2, "  ")
            return True
        if _TABLE_RE.match(window):
            self._table = []
            return self._capture_table_row(self._table, final)
        # could a longer window still turn into one of the above?
        if not complete and (
            _FENCE.startswith(window)
            or re.fullmatch(r"#{1,6}", window)
            or re.fullmatch(r" {0,4}[-*]?", window)
            or window == ">"  # wait to see if a space follows before committing
        ):
            return None
        self._start_line(0, "", at_indent=True)  # a plain line hangs under its own indent
        return True

    # -- tables: rows buffer until the block ends, then render aligned --

    def _capture_table_row(self, rows: list[str], final: bool):
        """Buffers one complete |-row; returns None to wait for its newline."""
        nl = self._buf.find("\n")
        if nl < 0:
            if not final:
                return None
            rows.append(self._buf)
            self._buf = ""
        else:
            rows.append(self._buf[:nl])
            self._buf = self._buf[nl + 1:]
        return True

    def _emit_table(self, out: list[str]) -> None:
        """Renders the buffered block as aligned columns (bold header, dim
        rule and borders), never word-wrapped; without the header/separator
        shape the lines replay as ordinary text."""
        lines = self._table or []
        self._table = None
        rows = [_split_row(line) for line in lines]
        if len(rows) < 2 or not _is_separator_row(rows[1]):
            self._replay_plain(out, lines)
            return
        aligns = [_alignment(cell) for cell in rows[1]]
        rendered = [[self._inline(cell) for cell in row] for row in [rows[0]] + rows[2:]]
        ncols = max(len(row) for row in rendered)
        aligns += ["left"] * (ncols - len(aligns))
        widths = [0] * ncols
        for row in rendered:
            for i, cell in enumerate(row):
                widths[i] = max(widths[i], _visible_len(cell))
        border = f" {ui.DIM}│{ui.RESET} "
        for r, row in enumerate(rendered):
            cells = []
            for i in range(ncols):
                cell = row[i] if i < len(row) else ""
                pad = widths[i] - _visible_len(cell)
                if aligns[i] == "right":
                    cell = " " * pad + cell
                elif aligns[i] == "center":
                    cell = " " * (pad // 2) + cell + " " * (pad - pad // 2)
                elif i < ncols - 1:  # left: the last column needs no padding
                    cell = cell + " " * pad
                if r == 0:
                    cell = ui.BOLD + cell + ui.RESET
                cells.append(cell)
            out.append(border.join(cells) + "\n")
            if r == 0:  # dim rule under the header row
                out.append(ui.DIM + "─┼─".join("─" * w for w in widths) + ui.RESET + "\n")
        self._prev = "\n"

    def _replay_plain(self, out: list[str], lines: list[str]) -> None:
        """|-lines that never formed a table render as the plain text they are."""
        for line in lines:
            self._start_line(0, "", at_indent=True)
            pending = self._buf
            self._buf = line + "\n"
            self._consume_inline(out, final=False)
            self._buf = pending

    def _inline(self, text: str) -> str:
        """One cell's inline markdown rendered standalone, never wrapped."""
        sub = MarkdownStream(self.color)
        sub._line_start = False  # cells are mid-line content, not line starts
        return sub.feed(text) + sub.flush()

    def _consume_inline(self, out: list[str], final: bool) -> bool:
        """Emits until the line ends or lookahead runs dry; False means wait."""
        buf = self._buf
        n = len(buf)
        i = 0
        while i < n:
            ch = buf[i]

            # inside a [label](url): capture the label, then drop the url
            if self._link == _LINK_LABEL:
                if ch == "]":
                    if i + 1 < n:
                        if buf[i + 1] == "(":
                            self._link, self._url_depth = _LINK_URL, 1
                            i += 2
                            continue
                        self._emit_plain(out, "[" + self._link_label + "]")
                        self._link, self._link_label = _LINK_NONE, ""
                        i += 1
                        continue
                    if final:
                        self._emit_plain(out, "[" + self._link_label + "]")
                        self._link, self._link_label = _LINK_NONE, ""
                        i += 1
                        continue
                    self._buf = buf[i:]  # need the char after ']' to decide
                    return False
                if ch == "\n":  # a label never spans lines; it was not a link
                    self._emit_plain(out, "[" + self._link_label)
                    self._link, self._link_label = _LINK_NONE, ""
                else:
                    self._link_label += ch
                    i += 1
                    continue
            elif self._link == _LINK_URL:
                if ch == "\n":  # unterminated url; keep the label, drop the rest
                    self._emit_plain(out, self._link_label)
                    self._link, self._link_label = _LINK_NONE, ""
                else:
                    if ch == "(":
                        self._url_depth += 1
                    elif ch == ")":
                        self._url_depth -= 1
                        if self._url_depth == 0:
                            self._emit_plain(out, self._link_label)
                            self._link, self._link_label = _LINK_NONE, ""
                    i += 1
                    continue

            if ch == "\n":
                self._flush_word(out)
                if self._any_style() and not self._fence:
                    out.append(ui.RESET)
                self._bold = self._italic = self._code = False
                self._header = self._quote = self._fence_header = False
                out.append("\n")
                if self._fence:
                    out.append(self._style())
                self._prev = "\n"
                self._col, self._hang, self._at_indent = 0, "", False
                self._line_start = True
                self._buf = buf[i + 1:]
                return True
            if self._fence or self._fence_header:
                out.append(ch)  # verbatim, never wrapped
                self._prev = ch
                i += 1
                continue
            if self._at_indent and self.width is not None:
                if ch == " ":  # a plain line's leading indent seeds its hang
                    out.append(" ")
                    self._hang += " "
                    self._col += 1
                    self._prev = " "
                    i += 1
                    continue
                self._at_indent = False
            if ch == "[" and not self._code:
                self._link, self._link_label = _LINK_LABEL, ""
                i += 1
                continue
            if ch == "`":
                self._code = not self._code
                self._emit_ansi(out, self._restyle())
                i += 1
                continue
            if ch == "*" and not self._code:
                if i + 1 >= n and not final:
                    self._buf = buf[i:]
                    return False  # might be the first half of **
                nxt = buf[i + 1: i + 2]
                if nxt == "*":
                    self._bold = not self._bold
                    self._emit_ansi(out, self._restyle())
                    i += 2
                    continue
                if not self._italic and nxt and not nxt.isspace() and (
                    self._prev.isspace() or self._prev in "([{'\"-"
                ):
                    self._italic = True
                    self._emit_ansi(out, self._restyle())
                    i += 1
                    continue
                if self._italic and not self._prev.isspace():
                    self._italic = False
                    self._emit_ansi(out, self._restyle())
                    i += 1
                    continue
                self._emit_char(out, "*")
                i += 1
                continue
            if ch == " ":
                self._emit_space(out)
                i += 1
                continue
            self._emit_char(out, ch)
            i += 1
        self._buf = ""
        return True
