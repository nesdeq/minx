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


def test_links_render_as_label_only():
    assert visible(render("see ([toms.com](https://x.com/a?b=1)) ok")) == "see (toms.com) ok"
    assert visible(render("[AMD](https://en.wikipedia.org/wiki/AMD_(company)) x")) == "AMD x"
    assert visible(render("array[0] and x[1]")) == "array[0] and x[1]"  # not links
    assert visible(render("[unclosed label")) == "[unclosed label"
    assert visible(render("[a](b")) == "a"  # dangling url keeps the label


def test_link_split_across_deltas_is_invariant():
    s = "go ([toms.com](https://x.com/y)) now"
    ref = visible(render(s))
    assert ref == "go (toms.com) now"
    for cut in range(len(s) + 1):
        md = MarkdownStream(color=True)
        assert visible(md.feed(s[:cut]) + md.feed(s[cut:]) + md.flush()) == ref


def _wrap(s, width, *cuts):
    md = MarkdownStream(color=True, width=width)
    if not cuts:
        chunks = [s]
    else:
        chunks, prev = [], 0
        for c in sorted(cuts):
            chunks.append(s[prev:c]); prev = c
        chunks.append(s[prev:])
    return "".join(md.feed(c) for c in chunks) + md.flush()


def test_wrap_hangs_under_bullet():
    lines = visible(_wrap("- one two three four five six seven eight\n", 24)).split("\n")
    assert lines[0].startswith("• ")
    assert len(lines) > 2  # it actually wrapped
    assert all(l.startswith("  ") for l in lines[1:] if l)  # continuations hang under '• '


def test_wrap_hangs_under_nested_bullet():
    lines = visible(_wrap("  - deeply nested and quite long so it wraps here now\n", 24)).split("\n")
    assert all(l.startswith("    ") for l in lines[1:] if l)  # hang at 4 (2 indent + '• ')


def test_wrap_is_chunk_invariant():
    s = "- alpha beta gamma delta epsilon zeta eta theta iota kappa lambda\n"
    ref = _wrap(s, 20)
    for cut in range(len(s) + 1):
        assert _wrap(s, 20, cut) == ref


def test_fence_content_not_wrapped():
    long = "x" * 60
    assert long in visible(_wrap(f"```\n{long}\n```\n", 20))


def test_wrap_off_leaves_no_hard_breaks():
    # width=None must not insert any newlines beyond the ones in the text.
    assert visible(_wrap("a very long line with many words and no explicit breaks", None)) == \
        "a very long line with many words and no explicit breaks"


def test_wrap_word_at_edge_emits_no_trailing_space():
    # A word ending exactly at the width must not be followed by a separator
    # space that pushes the line one column past the width.
    lines = visible(_wrap("ab cd", 2)).split("\n")
    assert lines == ["ab", "cd"]
    assert all(len(l) <= 2 for l in lines)
