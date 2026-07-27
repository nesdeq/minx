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
            chunks.append(s[prev:c])
            prev = c
        chunks.append(s[prev:])
    return "".join(md.feed(c) for c in chunks) + md.flush()


def test_wrap_hangs_under_bullet():
    lines = visible(_wrap("- one two three four five six seven eight\n", 24)).split("\n")
    assert lines[0].startswith("• ")
    assert len(lines) > 2  # it actually wrapped
    assert all(line.startswith("  ") for line in lines[1:] if line)  # hang under '• '


def test_wrap_hangs_under_nested_bullet():
    lines = visible(_wrap("  - deeply nested and quite long so it wraps here now\n", 24)).split("\n")
    assert all(line.startswith("    ") for line in lines[1:] if line)  # hang at 4 (2 indent + '• ')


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
    assert all(len(line) <= 2 for line in lines)


def test_table_renders_aligned_columns():
    out = render("| Name | Qty |\n|---|---|\n| apple | 1 |\n| kiwi | 22 |\nafter\n")
    lines = visible(out).splitlines()
    assert lines[0] == "Name  │ Qty"
    assert lines[1] == "──────┼────"
    assert lines[2] == "apple │ 1"
    assert lines[3] == "kiwi  │ 22"
    assert lines[4] == "after"
    assert ui.BOLD in out and ui.DIM in out


def test_table_alignment_markers():
    out = render("| l | c | r |\n|:--|:-:|--:|\n| xx | yy | zz |\n| a | b | c |\n")
    lines = visible(out).splitlines()
    assert lines[0] == "l  │ c  │  r"
    assert lines[2] == "xx │ yy │ zz"
    assert lines[3] == "a  │ b  │  c"


def test_table_cells_sized_by_visible_text():
    # Inline markers render inside cells; column width counts visible chars only.
    out = render("| **bold** | `code` |\n|---|---|\n| plainer | x |\n")
    lines = visible(out).splitlines()
    assert lines[0] == "bold    │ code"
    assert lines[2] == "plainer │ x"
    assert ui.CYAN in out  # the `code` span kept its style inside the cell


def test_pipe_lines_without_separator_replay_as_plain_text():
    assert visible(render("| not a table\nnext\n")) == "| not a table\nnext\n"


def test_lone_pipe_line_at_flush_replays():
    # A header-only block is not a table; replay emits it as its own line.
    assert visible(render("| a | b |")) == "| a | b |\n"


def test_blank_line_ends_table():
    v = visible(render("| a | b |\n|---|---|\n| x | y |\n\ntail\n"))
    assert "x │ y" in v and "tail" in v


def test_table_ragged_row_padded():
    lines = visible(render("| a | b | c |\n|---|---|---|\n| x |\n")).splitlines()
    assert lines[2].count("│") == 2  # missing cells still draw their borders


def test_table_inside_fence_stays_verbatim():
    out = visible(render("```\n| a | b |\n|---|---|\n```\n"))
    assert "| a | b |" in out and "|---|---|" in out


def test_table_never_word_wrapped():
    md = MarkdownStream(color=True, width=10)
    out = md.feed("| aaaaaaaa | bbbbbbbb |\n|---|---|\n| x | y |\n") + md.flush()
    assert "aaaaaaaa │ bbbbbbbb" in visible(out)


def test_table_chunk_invariant():
    s = "before\n| a | bb |\n|---|---|\n| cc | d |\nafter\n"
    ref = render(s)
    for cut in range(len(s) + 1):
        md = MarkdownStream(color=True)
        assert md.feed(s[:cut]) + md.feed(s[cut:]) + md.flush() == ref


def test_control_bytes_stripped_before_render():
    # Neutralized, not beautified: the ESC and BEL bytes vanish, so the
    # terminal sees "[31m" as harmless literal text.
    out = render("safe\x1b[31m text\x07\x00")
    assert "\x1b[31m" not in out and "\x07" not in out and "\x00" not in out
    assert visible(out) == "safe[31m text"


def test_passthrough_strips_controls_too():
    md = MarkdownStream(color=False)
    assert md.feed("x\x1b]0;evil\x07y") == "x]0;evily"  # ESC and BEL gone


def test_crlf_deltas_normalize_to_lf():
    assert visible(render("a\r\nb\r\n")) == "a\nb\n"


# OpenAI citation tokens:  cite  <refs>  (delimiters invisible).
_CITE_OPEN, _CITE_DELIM, _CITE_CLOSE = chr(0xE200), chr(0xE202), chr(0xE201)


def _cite(*sources: str) -> str:
    return _CITE_OPEN + "cite" + _CITE_DELIM + _CITE_DELIM.join(sources) + _CITE_CLOSE


def test_citation_token_stripped_whole():
    assert visible(render("oil risk rose" + _cite("nytimes.com") + ".")) == "oil risk rose."


def test_multi_source_citation_stripped_whole():
    assert visible(render("cap" + _cite("techcrunch.com", "slashdot.org") + " x")) == "cap x"


def test_citation_split_across_deltas_is_invariant():
    s = "a" + _cite("nytimes.com", "slashdot.org") + "b"
    ref = visible(render(s))
    assert ref == "ab"  # the whole token vanishes, no "cite" residue
    for cut in range(len(s) + 1):
        md = MarkdownStream(color=True)
        assert visible(md.feed(s[:cut]) + md.feed(s[cut:]) + md.flush()) == ref


def test_unterminated_citation_releases_the_rest_of_the_message():
    # An unclosed token makes _decite hold every later chunk; dropping the hold
    # at flush would silently erase the whole tail of the reply.
    md = MarkdownStream(color=True)
    out = md.feed("Revenue rose " + _CITE_OPEN + "cite" + _CITE_DELIM + "reuters.com")
    out += md.feed(", beating forecasts.")
    out += md.flush()
    assert "beating forecasts." in visible(out)
    assert _CITE_OPEN not in out and _CITE_CLOSE not in out


def test_unterminated_citation_releases_in_no_color_mode_too():
    md = MarkdownStream(color=False)
    out = md.feed("a" + _CITE_OPEN + "cite") + md.feed("rest of the message")
    assert "rest of the message" in out + md.flush()


def test_citation_stripped_in_no_color_passthrough():
    md = MarkdownStream(color=False)
    assert md.feed("x" + _cite("src") + "y") == "xy"
    md.flush()
