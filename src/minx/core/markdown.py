"""Incremental markdown-to-ANSI rendering for streamed responses.

Basic constructs, chosen for terminal readability while preserving
token-level streaming: **bold**, *italic* or _italic_, `code`, [label](url) rendered as
the label alone (the url is dropped, since web sources are listed separately),
# headers (the top two levels colored, so a reply's sections stay distinct
from its subsections), - bullets, 1. ordered items (the number kept), > quotes,
``` fences (markers and info string dropped, every body line under a dim │
gutter, contents verbatim), and | tables (rows buffer until the block ends,
then render as aligned columns sized to their content: bold header, dim rule
and borders; cells split on raw '|'). A marker is markup, not content: it
scopes the line and is never echoed, the same way `code` drops its backticks.
Inline styles reset at every newline so a missed closing marker can never bleed
across lines. Input is stripped of control bytes (terminal-injection guard,
ui.strip_controls) in every mode; with colors disabled the stream otherwise
passes through untouched.

A line's leading spaces are its indent, stripped before the prefix above is
matched and re-emitted in front of the rendered marker, so a construct nested
at any depth still renders.

Given a wrap width, long lines are word-wrapped and continuation lines hang
under a bullet's or item number's content, under a heading's or plain line's own
indent, and under a quote's gutter, which runs the height of the block; code
fences are never wrapped. A table is fitted, not wrapped as a whole: the widest
columns shrink until the row fits, their cells wrap inside the column they were
given, and a row stands as tall as its tallest cell. A token with no break in it
(a bare URL) overruns the width rather than being split, so it stays one thing
the terminal can linkify. The wrapped output depends only on the text, not on
how it is split into feed() chunks.

feed() may hold back a small ambiguous tail (an unfinished line prefix, a
trailing marker or link split across deltas, a fence's marker line, a table's
rows until the block ends, an underscore whose line has not yet shown a
closer, or the final word when wrapping); flush() releases it and resets.

Underscore emphasis is read under stricter rules than the asterisk's, because
identifiers carry underscores and eating one renames the thing in front of the
user. A lone underscore opens only where CommonMark's flanking rules allow it
AND the rest of the line holds a closer; an underscore still inside the
opener's own word settles it as a name outright, so _leading_underscore keeps
its marker whatever follows on the line; and a run of two or more (__init__) is
never a marker at all. The delimiter that opened a span is the only one that
may close it, so the two spellings never cross.
"""

from __future__ import annotations

import re

from minx import ui

_FENCE = "```"
_GUTTER = "│ "  # the left rule a fenced block and a quote both hang from
_BULLET = "• "

# CommonMark's longest line prefix (a nine-digit ordered marker) plus the one
# char that lets a full window disprove one: at exactly the marker's length a
# complete marker and a still-growing one fill it alike.
_PREFIX_WINDOW = len("123456789. ") + 1

_HEADER_RE = re.compile(r"^(#{1,6}) ")
_BULLET_RE = re.compile(r"^[-*+] ")
_ORDERED_RE = re.compile(r"^(\d{1,9}[.)]) ")
_QUOTE_RE = re.compile(r"^> ?")
_SEP_CELL_RE = re.compile(r":?-+:?")  # one separator-row cell, e.g. ---, :--:, --:
_ANSI_RE = re.compile(r"\033\[[0-9;]*m")

# A line start short enough to still grow into one of the prefixes above.
_PARTIAL_PREFIX_RE = re.compile(r"#{1,6}|[-*+]|>|\d{1,9}[.)]?")
# In a fence only spaces-backticks-spaces can still close it; the rest streams.
_PARTIAL_CLOSE_RE = re.compile(r" *`* *")

# Per header level 1-6; the top two carry color so ## and ### differ on sight.
_HEADER_STYLES = (ui.BOLD + ui.CYAN, ui.BOLD + ui.CYAN, ui.BOLD, ui.BOLD, ui.BOLD, ui.BOLD)

# OpenAI citation tokens (\ue200 opens, \ue201 closes) render invisibly; drop the span
_CITE_OPEN, _CITE_CLOSE = "", ""
_CITE_MARKS = re.compile(r"[-]")  # open, close, and the source separator between them


def _split_row(line: str) -> list[str]:
    """Cells of one |-row: outer pipes dropped, split on raw '|' (escaped and
    code-span pipes are not special-cased; models do not emit them)."""
    stripped = line.strip()
    stripped = stripped.removeprefix("|")
    stripped = stripped.removesuffix("|")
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


def _ansi_state(text: str) -> str:
    """The styling still in effect after text: every code it emitted, with a
    reset clearing what came before. A wrapped cell reopens this on each
    continuation line, since the border between columns resets the terminal."""
    state: list[str] = []
    for seq in _ANSI_RE.findall(text):
        if seq == ui.RESET:
            state.clear()
        else:
            state.append(seq)
    return "".join(state)

def _is_punct(ch: str) -> bool:
    """Flanking's punctuation class: neither alphanumeric nor space, and "" (the
    end of the text) is neither."""
    return bool(ch) and not ch.isalnum() and not ch.isspace()


def _flanking(prev: str, nxt: str) -> tuple[bool, bool]:
    """CommonMark's (left, right) flanking pair for one delimiter. "" on either
    side means the text ends there, which counts as whitespace."""
    left = bool(nxt) and not nxt.isspace() and (
        not _is_punct(nxt) or not prev or prev.isspace() or _is_punct(prev)
    )
    right = bool(prev) and not prev.isspace() and (
        not _is_punct(prev) or not nxt or nxt.isspace() or _is_punct(nxt)
    )
    return left, right


# Link capture phases.
_LINK_NONE, _LINK_LABEL, _LINK_URL = 0, 1, 2


class MarkdownStream:
    """Feeds streamed text through a small renderer state machine."""

    def __init__(self, color: bool, width: int | None = None) -> None:
        self.color = color
        self.width = width if (width and width > 0) else None
        self._buf = ""
        self._line_start = True
        # fences: the opener's backtick count (a longer run holds shorter ones)
        # and its indent, which the block re-anchors at
        self._fence = False
        self._fence_len = 0
        self._fence_indent = 0
        self._bold = False
        self._italic = False
        self._italic_mark = ""  # the delimiter that opened it; only it may close it
        self._code = False
        self._header = 0  # heading level, 0 outside one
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
        # wrapping: visible column, this line's continuation indent, and the
        # unplaced trailing word (raw text, visible width)
        self._col = 0
        self._hang = ""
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
        # _fence is absent: its gutter resets itself and fenced code carries no
        # styling, so a fence leaves nothing to close at line end
        return bool(
            self._bold
            or self._italic
            or self._code
            or self._header
            or self._quote
        )

    def _style(self) -> str:
        """ANSI for the current flag set; emitted after a reset on changes."""
        if self._fence:
            return ""  # the gutter marks the block, so the code itself stays plain
        codes = ""
        if self._header:
            codes += _HEADER_STYLES[self._header - 1]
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
        # past the hang indent and strictly inside the width: at the edge the
        # next word wraps anyway, so the space would only trail off the line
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
            and not self._fence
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

    def _start_line(self, col: int, hang: str) -> None:
        self._col = col
        self._hang = hang
        self._line_start = False

    def _classify_line_start(self, out: list[str], final: bool):
        """Handles constructs that only exist at column 0; returns None to wait."""
        if self._fence:
            return self._in_fence(out, final)
        buf = self._buf
        indent = len(buf) - len(buf.lstrip(" "))
        if indent == len(buf) and not final:
            return None  # only spaces so far; this line's marker may still follow
        rest = buf[indent:]
        window = rest[:_PREFIX_WINDOW]
        complete = len(rest) >= _PREFIX_WINDOW or "\n" in rest or final

        if self._table is not None:
            if rest.startswith("|"):
                return self._capture_table_row(self._table, final)
            self._emit_table(out)
            return True  # table closed; reclassify this line from scratch

        if rest.startswith(_FENCE[0]):
            run = len(rest) - len(rest.lstrip(_FENCE[0]))
            if run == len(rest) and not final:
                return None  # the run may still be growing into a longer fence
            if run >= len(_FENCE):
                return self._open_fence(indent, run, final)
            # one or two backticks open an inline code span, not a block

        match = _HEADER_RE.match(window)
        if match:
            self._header = len(match.group(1))
            self._buf = rest[match.end():]
            out.append(" " * indent + self._restyle())
            self._start_line(indent, " " * indent)
            return True
        match = _BULLET_RE.match(window)
        if match:
            self._buf = rest[match.end():]
            out.append(" " * indent + _BULLET)
            hang = indent + len(_BULLET)  # align continuations under the text
            self._start_line(hang, " " * hang)
            return True
        match = _ORDERED_RE.match(window)
        if match:
            marker = match.group(1) + " "  # the number is content; only the space is ours
            self._buf = rest[match.end():]
            out.append(" " * indent + marker)
            hang = indent + len(marker)
            self._start_line(hang, " " * hang)
            return True
        match = _QUOTE_RE.match(window)
        if match and (len(rest) > 1 or final):
            self._quote = True
            self._buf = rest[match.end():]
            out.append(" " * indent + self._restyle() + _GUTTER)
            hang = indent + len(_GUTTER)
            # the gutter runs the height of the block, so it continues on a wrap
            self._start_line(hang, " " * indent + _GUTTER)
            return True
        if rest.startswith("|"):
            self._table = []
            return self._capture_table_row(self._table, final)
        # could a longer window still turn into one of the above?
        if not complete and _PARTIAL_PREFIX_RE.fullmatch(window):
            return None
        self._buf = rest
        out.append(" " * indent)
        self._start_line(indent, " " * indent)  # a plain line hangs under its own indent
        return True

    # -- fenced code: markers consumed, body under a gutter, never wrapped --

    def _open_fence(self, indent: int, run: int, final: bool):
        """Swallows the whole ```lang marker line; it is markup, so it renders
        as nothing. Returns None until that line's newline arrives, since the
        info string belongs to the marker and must not reach the terminal."""
        nl = self._buf.find("\n")
        if nl < 0 and not final:
            return None
        self._buf = "" if nl < 0 else self._buf[nl + 1:]
        self._fence, self._fence_len, self._fence_indent = True, run, indent
        return True

    def _in_fence(self, out: list[str], final: bool):
        """One line inside a fence: the closing marker, or a body line under
        the gutter. Waits only while the line so far could still close the
        block, so ordinary code streams out as it arrives."""
        buf = self._buf
        nl = buf.find("\n")
        if nl < 0 and not final and _PARTIAL_CLOSE_RE.fullmatch(buf):
            return None
        line = buf if nl < 0 else buf[:nl]
        if self._closes_fence(line):
            self._buf = "" if nl < 0 else buf[nl + 1:]
            self._fence = False
            return True
        # the opener's own indent scoped the block, so it is not part of the code
        strip = min(self._fence_indent, len(line) - len(line.lstrip(" ")))
        self._buf = buf[strip:]
        glyph = _GUTTER if line[strip:] else _GUTTER.rstrip()  # no trailing space on a blank line
        out.append(" " * self._fence_indent + ui.RESET + ui.DIM + glyph + self._restyle())
        self._start_line(self._fence_indent + len(_GUTTER), "")
        return True

    def _closes_fence(self, line: str) -> bool:
        """A closing marker is at least as long as the opener with nothing but
        space after it; a shorter run, or one carrying an info string, is code."""
        stripped = line.lstrip(" ")
        run = len(stripped) - len(stripped.lstrip(_FENCE[0]))
        return run >= self._fence_len and not stripped[run:].strip()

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

    def _column_widths(self, natural: list[int], gap: int) -> list[int]:
        """Column widths for one table: the natural ones when the whole row
        fits, otherwise the widest cap that does, so narrow columns keep their
        size and only the wide ones give ground. A width too small to seat one
        visible column per column gives up and lets the row overrun, the answer
        ui already gives an impossible wrap."""
        if self.width is None:
            return natural
        budget = self.width - gap * (len(natural) - 1)
        if sum(natural) <= budget or budget < len(natural):
            return natural
        lo, hi = 1, max(natural)
        while lo < hi:  # the largest cap whose capped total still fits
            mid = (lo + hi + 1) // 2
            if sum(min(w, mid) for w in natural) <= budget:
                lo = mid
            else:
                hi = mid - 1
        widths = [min(w, lo) for w in natural]
        # the cap's leftover is too small to raise it again, so it goes to the
        # columns it cut, widest first, and the table fills its width
        slack = budget - sum(widths)
        for i in sorted((i for i, w in enumerate(natural) if w > lo), key=lambda i: -natural[i]):
            if slack <= 0:
                break
            widths[i] += 1
            slack -= 1
        return widths

    def _emit_table(self, out: list[str]) -> None:
        """Renders the buffered block as aligned columns (bold header, dim rule
        and borders) fitted to the wrap width, each row as tall as its tallest
        cell; without the header/separator shape the lines replay as ordinary
        text."""
        lines = self._table or []
        self._table = None
        rows = [_split_row(line) for line in lines]
        if len(rows) < 2 or not _is_separator_row(rows[1]):
            self._replay_plain(out, lines)
            return
        aligns = [_alignment(cell) for cell in rows[1]]
        body = [rows[0], *rows[2:]]
        ncols = max(len(row) for row in body)
        aligns += ["left"] * (ncols - len(aligns))
        border = f" {ui.DIM}│{ui.RESET} "
        # measured unwrapped first: a cell holds no newline, so each is one line
        rendered = [[self._inline(cell) for cell in row] for row in body]
        natural = [0] * ncols
        for row in rendered:
            for i, cell_lines in enumerate(row):
                natural[i] = max(natural[i], _visible_len(cell_lines[0]))
        widths = self._column_widths(natural, _visible_len(border))
        if widths != natural:  # re-render from the source text; ANSI cannot re-feed
            rendered = [
                [self._inline(cell, widths[i]) for i, cell in enumerate(row)] for row in body
            ]
        for r, row in enumerate(rendered):
            for n in range(max((len(cell_lines) for cell_lines in row), default=1)):
                cells = []
                for i in range(ncols):
                    cell = row[i][n] if i < len(row) and n < len(row[i]) else ""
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
            indent = len(line) - len(line.lstrip(" "))
            out.append(" " * indent)
            self._start_line(indent, " " * indent)
            pending = self._buf
            self._buf = line[indent:] + "\n"
            self._consume_inline(out, final=False)
            self._buf = pending

    def _inline(self, text: str, width: int | None = None) -> list[str]:
        """One cell's inline markdown rendered standalone, as the lines it
        occupies in a column of the given width. The sub-renderer wraps it, so a
        cell breaks where prose would and an unbreakable token overruns rather
        than splitting; each continuation reopens the style the border reset."""
        sub = MarkdownStream(self.color, width)
        sub._line_start = False  # cells are mid-line content, not line starts
        rendered: list[str] = []
        carried = ""
        for line in (sub.feed(text) + sub.flush()).split("\n"):
            rendered.append(carried + line)
            carried = _ansi_state(rendered[-1])
        return rendered

    def _underscore_closes(self, buf: str, start: int, final: bool):
        """Whether a lone '_' later on this line can close emphasis opened just
        before start; None while the line is too short to say.

        Requiring the closer up front is what keeps identifiers intact: without
        it _leading_underscore would open on its first underscore, eat the
        marker, and italicise the name to the end of the line. An underscore
        still inside the opener's own word settles it earlier and harder, since
        no closer later on the line can make _leading_underscore emphasis.
        """
        n = len(buf)
        j = start
        in_first_word = True  # an underscore still inside it makes this a name
        while j < n:
            ch = buf[j]
            if ch == "\n":
                return False
            if ch.isspace():
                in_first_word = False
                j += 1
                continue
            if ch != "_":
                j += 1
                continue
            run = 1
            while j + run < n and buf[j + run] == "_":
                run += 1
            if j + run >= n and not final:
                return None
            if run != 1:
                if in_first_word:
                    return False
                j += run
                continue
            nxt = buf[j + 1] if j + 1 < n else ""
            left, right = _flanking(buf[j - 1], nxt)
            if right and (not left or _is_punct(nxt)):
                return True
            if in_first_word:
                return False  # snake_case: the opener belongs to the identifier
            j += 1
        return False if final else None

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
                if self._any_style():
                    out.append(ui.RESET)
                self._bold = self._italic = self._code = False
                self._italic_mark = ""
                self._header, self._quote = 0, False
                out.append("\n")
                self._prev = "\n"
                self._col, self._hang = 0, ""
                self._line_start = True
                self._buf = buf[i + 1:]
                return True
            if self._fence:
                out.append(ch)  # verbatim, never wrapped
                self._prev = ch
                i += 1
                continue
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
                    self._italic, self._italic_mark = True, "*"
                    self._emit_ansi(out, self._restyle())
                    i += 1
                    continue
                if self._italic_mark == "*" and not self._prev.isspace():
                    self._italic, self._italic_mark = False, ""
                    self._emit_ansi(out, self._restyle())
                    i += 1
                    continue
                self._emit_char(out, "*")
                i += 1
                continue
            if ch == "_" and not self._code:
                run = 1
                while i + run < n and buf[i + run] == "_":
                    run += 1
                if i + run >= n and not final:
                    self._buf = buf[i:]
                    return False  # the run, and the char judging it, may still grow
                if run != 1:  # a __dunder__ run is an identifier here, never a marker
                    self._emit_plain(out, "_" * run)
                    i += run
                    continue
                nxt = buf[i + 1] if i + 1 < n else ""
                left, right = _flanking(self._prev, nxt)
                if self._italic_mark == "_" and right and (not left or _is_punct(nxt)):
                    self._italic, self._italic_mark = False, ""
                    self._emit_ansi(out, self._restyle())
                    i += 1
                    continue
                if not self._italic and left and (not right or _is_punct(self._prev)):
                    closes = self._underscore_closes(buf, i + 1, final)
                    if closes is None:
                        self._buf = buf[i:]
                        return False  # only the rest of the line can decide
                    if closes:
                        self._italic, self._italic_mark = True, "_"
                        self._emit_ansi(out, self._restyle())
                        i += 1
                        continue
                self._emit_char(out, "_")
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
