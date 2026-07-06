"""Streamed markdown renderer tests."""

import re

from minx.core.markdown import MarkdownStream
from minx import ui

_ANSI = re.compile(r"\033\[[0-9;]*m")


def render(*chunks: str) -> str:
    md = MarkdownStream(color=True)
    out = "".join(md.feed(c) for c in chunks)
    return out + md.flush()


def visible(text: str) -> str:
    return _ANSI.sub("", text)


def test_no_color_is_passthrough():
    md = MarkdownStream(color=False)
    assert md.feed("**raw** `x`") == "**raw** `x`"
    assert md.flush() == ""


def test_bold_split_across_deltas():
    out = render("**bo", "ld** plain")
    assert ui.BOLD in out
    assert visible(out) == "bold plain"


def test_marker_split_at_star_boundary():
    out = render("some *", "*bold**")
    assert ui.BOLD in out
    assert visible(out) == "some bold"


def test_inline_code():
    out = render("run `ls -la` now")
    assert ui.CYAN in out
    assert visible(out) == "run ls -la now"


def test_header_line():
    out = render("# Title\nbody")
    assert ui.BOLD in out
    assert visible(out) == "Title\nbody"


def test_bullets_become_dots():
    assert visible(render("- one\n- two\n")) == "• one\n• two\n"
    assert visible(render("  - nested\n")) == "  • nested\n"


def test_quote_prefix():
    assert visible(render("> wisdom\n")) == "│ wisdom\n"


def test_fence_contents_verbatim():
    out = render("```py\n- not a bullet\n**raw**\n```\ndone")
    assert visible(out) == "```py\n- not a bullet\n**raw**\n```\ndone"
    assert ui.DIM in out


def test_multiplication_star_survives():
    assert visible(render("3 * 4 = 12")) == "3 * 4 = 12"


def test_styles_reset_at_newline():
    out = render("**unclosed\nnext")
    assert visible(out) == "unclosed\nnext"
    assert out.count(ui.RESET) >= 1


def test_flush_releases_held_tail():
    md = MarkdownStream(color=True)
    assert visible(md.feed("waiting *")) == "waiting "
    tail = md.flush()
    assert visible(tail) == "*"


def test_quote_marker_split_across_deltas():
    # A blockquote '>' arriving as its own chunk must still render as '│',
    # exactly as when the whole line arrives together (chunk invariance).
    whole = visible(render("> wisdom\n"))
    assert whole == "│ wisdom\n"
    assert visible(render(">", " wisdom\n")) == whole
    assert visible(render(">", " ", "wisdom", "\n")) == whole
    assert visible(render("> ", "wisdom\n")) == whole
