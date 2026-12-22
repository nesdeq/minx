"""The terminal's streamed markdown renderer: every construct, chunk invariance, wrapping and fitted tables."""

import itertools
import re

from minx import ui
from minx.core.markdown import MarkdownStream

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


def test_fence_contents_verbatim_under_a_gutter():
    # the markers and info string are markup: they scope the block and never reach the terminal, as `code` drops its backticks
    out = render("```py\n- not a bullet\n**raw**\n```\ndone")
    assert visible(out) == "│ - not a bullet\n│ **raw**\ndone"
    assert ui.DIM in out


def test_fence_blank_line_keeps_a_bare_gutter():
    # a trailing space on an empty gutter line leaves the block ragged, so the glyph stands alone
    assert visible(render("```\na\n\nb\n```\n")) == "│ a\n│\n│ b\n"


def test_indented_fence_renders_as_code():
    # a fence opens at any indent, so a nested one still frames its body: '- x' stays literal, never a bullet
    out = render("1. step\n   ```sh\n   - x\n   ```\n")
    assert visible(out) == "1. step\n   │ - x\n"


def test_longer_fence_holds_a_shorter_one():
    # a four-backtick fence is how a model quotes markdown holding a fence; closing on the inner one spills prose
    out = render("````md\n```py\nx\n```\n````\ndone")
    assert visible(out) == "│ ```py\n│ x\n│ ```\ndone"


def test_fence_marker_line_never_reaches_the_terminal():
    md = MarkdownStream(color=True)
    assert visible(md.feed("```pyth")) == ""  # the info string is held, not printed
    assert visible(md.feed("on\ncode\n```\n")) == "│ code\n"
    md.flush()


def test_backticks_after_a_triple_run_make_inline_code_not_a_fence():
    # CommonMark: a backtick fence's info string holds no backtick, so this line is a span and the lines after it are prose
    out = render("```print(1)``` prints one\nand this line is prose\nso is this\n")
    assert visible(out) == "print(1) prints one\nand this line is prose\nso is this\n"
    assert ui.CYAN in out  # the span is inline code, not a gutter block


def test_an_indented_triple_run_with_a_closing_run_is_inline_code():
    assert visible(render("  ```a``` b\n")) == "  a b\n"


def test_an_unterminated_triple_run_line_waits_for_the_flush():
    md = MarkdownStream(color=True)
    assert md.feed("```a``` b") == ""  # the line's end decides, so it is held
    assert visible(md.flush()) == "a b"


def test_ordered_item_hangs_under_its_text():
    # a plain line hangs under its own indent, so only a marker read as one puts continuations past it
    for marker in ("10. ", "2) ", "123456789. "):
        lines = visible(_wrap(f"{marker}one two three four five six seven eight\n", 24)).split("\n")
        assert lines[0].startswith(marker)
        assert len(lines) > 2, marker  # it actually wrapped
        assert all(line.startswith(" " * len(marker)) for line in lines[1:] if line), marker
    lines = visible(_wrap("1234567890. ten digits is no marker so it wraps flush\n", 24)).split("\n")
    assert all(not line.startswith(" ") for line in lines)


def test_a_star_bullet_is_a_bullet():
    assert visible(render("* one\n* two\n")) == "• one\n• two\n"


def test_seven_hashes_are_no_header():
    out = render("####### x\n")
    assert visible(out) == "####### x\n"
    assert ui.BOLD not in out


def test_a_reply_that_ends_inside_a_style_closes_it():
    # the terminal keeps a style until told otherwise, so the reply's end must reset it
    for text in ("> quote", "# head", "`open code"):
        assert render(text).endswith(ui.RESET), text


def test_deeply_nested_bullet_still_renders():
    # indent is a count, not a bounded pattern, so a third level renders its bullet rather than a raw '-'
    assert visible(render("        - deep\n")) == "        • deep\n"
    assert visible(render("+ plus\n")) == "• plus\n"


def test_header_levels_are_visually_distinct():
    section = render("## Section\n")
    subsection = render("### Subsection\n")
    assert ui.CYAN in section and ui.CYAN not in subsection
    assert ui.BOLD in section and ui.BOLD in subsection
    assert visible(section) == "Section\n" and visible(subsection) == "Subsection\n"


def test_multiplication_star_survives():
    assert visible(render("3 * 4 = 12")) == "3 * 4 = 12"


def test_a_shell_glob_star_stays_literal():
    # a star with no closer on its line is text, so the user reads the command the model wrote
    out = render("run rm *.tmp in the dir\n")
    assert visible(out) == "run rm *.tmp in the dir\n"
    assert ui.ITALIC not in out


def test_lone_stars_without_a_closing_star_stay_literal():
    # the second star follows whitespace, so it cannot close the first
    out = render("ls *.py and *.txt\n")
    assert visible(out) == "ls *.py and *.txt\n"
    assert ui.ITALIC not in out


def test_a_double_star_glob_stays_literal():
    out = render("use glob **/*.py here\n")
    assert visible(out) == "use glob **/*.py here\n"
    assert ui.BOLD not in out and ui.ITALIC not in out


def test_spaced_double_stars_stay_literal():
    # a double star before whitespace opens nothing, though another follows
    out = render("2 ** 3 and 4 ** 5\n")
    assert visible(out) == "2 ** 3 and 4 ** 5\n"
    assert ui.BOLD not in out


def test_an_unclosed_double_star_stays_literal():
    out = render("**unclosed\nnext")
    assert visible(out) == "**unclosed\nnext"
    assert ui.BOLD not in out


def test_a_star_that_cannot_close_is_not_a_closer():
    # CommonMark's right-flanking rule, which both windows follow: a star before a word, after a bracket or a space, closes nothing
    for text in (
        "call f(*args) and g(*args) too\n",
        "call f(**kwargs) and g(**kwargs) too\n",
        "**kwargs and **options are dicts\n",
        "**Note:**text\n",
        "5 **** rating\n",
    ):
        out = render(text)
        assert visible(out) == text, text
        assert ui.BOLD not in out and ui.ITALIC not in out, text


def test_a_double_star_that_cannot_close_stays_text_inside_bold():
    out = render("**a ** b** c")
    assert visible(out) == "a ** b c"
    assert ui.BOLD in out


def test_an_unclosed_star_beside_an_underscore_stays_literal():
    out = render("*foo_ bar")
    assert visible(out) == "*foo_ bar"
    assert ui.ITALIC not in out


def test_a_star_inside_a_code_span_is_not_a_closer():
    out = render("run *.py and `*.txt` now\n")
    assert visible(out) == "run *.py and *.txt now\n"
    assert ui.ITALIC not in out


def test_closed_star_emphasis_still_renders():
    bold = render("**bold** plain")
    assert ui.BOLD in bold and visible(bold) == "bold plain"
    italic = render("an *italic* word")
    assert ui.ITALIC in italic and visible(italic) == "an italic word"
    both = render("***both***")
    assert ui.BOLD + ui.ITALIC in both and visible(both) == "both"
    nested = render("*a **b** c*")
    assert ui.BOLD + ui.ITALIC in nested and visible(nested) == "a b c"


def test_a_star_waits_for_its_closer_and_the_flush_decides():
    md = MarkdownStream(color=True)
    assert visible(md.feed("an *ital")) == "an "  # held from the star
    assert visible(md.feed("ic* word")) == "italic word"
    md.flush()
    md = MarkdownStream(color=True)
    assert visible(md.feed("run rm *.tmp")) == "run rm "
    assert visible(md.flush()) == "*.tmp"


def test_table_cells_decide_their_stars_within_the_cell():
    # a star in one cell never pairs with a star in another
    out = render("| rm *.tmp | *x* |\n|---|---|\n| a | b |\n")
    assert visible(out).splitlines()[0] == "rm *.tmp │ x"
    assert ui.ITALIC in out


def test_underscore_italic_renders():
    out = render("an _italic_ word")
    assert ui.ITALIC in out
    assert visible(out) == "an italic word"
    assert visible(render("_multi word phrase_ done")) == "multi word phrase done"


def test_underscore_italic_combines_with_bold():
    both = render("**bold** and _italic_ together")
    assert ui.BOLD in both and ui.ITALIC in both
    assert visible(both) == "bold and italic together"
    nested = render("_italic with **bold** inside it_")
    assert ui.BOLD in nested and ui.ITALIC in nested
    assert visible(nested) == "italic with bold inside it"


def test_identifiers_keep_their_underscores():
    # an identifier that loses its underscores is silently renamed in front of the user
    for text in (
        "snake_case_identifier stays",
        "_leading_underscore stays",
        "trailing_ underscore",
        "_private",
        "a_b and c_d_e",
        # an underscore inside the opener's own word settles it as a name, whatever closer follows
        "_leading_underscore, __init__, x_.",
        "_a_b_ stays",
    ):
        out = render(text)
        assert visible(out) == text, text
        assert ui.ITALIC not in out, text


def test_a_run_of_two_underscores_is_never_a_marker():
    # __init__ is a name, not bold: only a lone underscore is read as markup.
    for text in ("__init__ and __main__ stay", "a __dunder__ run", "_a__b c_"):
        out = render(text)
        assert visible(out) == text, text
        assert ui.BOLD not in out and ui.ITALIC not in out, text


def test_an_underscore_span_reads_past_dunders_and_openers_to_its_closer():
    for text, shown in (("_a __b__ c_", "a __b__ c"), ("_a b _c d_", "a b _c d")):
        out = render(text)
        assert visible(out) == shown, text
        assert ui.ITALIC in out, text


def test_underscore_without_a_closer_on_its_line_stays_literal():
    # the opener waits for a closer later on the line, so a dangling underscore is text
    assert visible(render("end of line _dangling")) == "end of line _dangling"
    assert visible(render("_one\n_two\n")) == "_one\n_two\n"


def test_emphasis_delimiters_never_cross():
    # only the delimiter that opened a span may close it; the other spelling is ordinary text inside it
    assert visible(render("*foo_ bar")) == "*foo_ bar"  # the unclosed star stays
    assert visible(render("*foo_ bar*")) == "foo_ bar"
    assert visible(render("_foo* bar_")) == "foo* bar"
    assert visible(render("*star* and _under_ mixed")) == "star and under mixed"


def test_underscores_are_verbatim_in_code_spans_and_fences():
    assert visible(render("`code_with_underscores` here")) == "code_with_underscores here"
    assert visible(render("```\n_not_ emphasis\n```\n")) == "│ _not_ emphasis\n"


def test_an_underscore_inside_a_code_span_is_not_a_closer():
    # read as one, it opens an italic nothing closes and swallows the opener, which renames the identifier before it
    out = render("_see `_private_` now\n")
    assert visible(out) == "_see _private_ now\n"
    assert ui.ITALIC not in out
    closed = render("_a `x_` b_ c\n")  # a closer past the span still closes
    assert visible(closed) == "a x_ b c\n" and ui.ITALIC in closed


def test_underscore_emphasis_split_across_deltas_is_invariant():
    for s in ("an _italic_ word", "_leading_underscore x", "__init__ y", "a _b_c_ d"):
        ref = visible(render(s))
        for cut in range(len(s) + 1):
            md = MarkdownStream(color=True)
            assert visible(md.feed(s[:cut]) + md.feed(s[cut:]) + md.flush()) == ref, (s, cut)


def test_styles_reset_at_newline():
    out = render("`unclosed\nnext")
    assert visible(out) == "unclosed\nnext"
    assert out.count(ui.RESET) >= 1
    assert out.split("\n")[1] == "next"  # the second line carries no style


def test_flush_releases_held_tail():
    md = MarkdownStream(color=True)
    assert visible(md.feed("waiting *")) == "waiting "
    tail = md.flush()
    assert visible(tail) == "*"


def test_quote_marker_split_across_deltas():
    # a '>' arriving as its own chunk still renders '│', as when the whole line arrives together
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


def test_link_labels_render_their_inline_markdown():
    # a model names files as [`path`](path); both windows show code there, not backticks
    out = render("see [`src/x.py`](src/x.py) and [**Docs**](https://d) now")
    assert visible(out) == "see src/x.py and Docs now"
    assert ui.CYAN in out and ui.BOLD in out


def test_a_label_inside_bold_hands_the_bold_back():
    out = render("**see [`x`](u) now**")
    assert visible(out) == "see x now"
    assert ui.BOLD in out.split("x", 1)[1].split("now")[0]  # the label's reset is followed by the bold again


def test_an_image_shows_its_alt_text():
    assert visible(render("see ![a cat](cat.png) here")) == "see a cat here"
    assert visible(render("wow! nice!")) == "wow! nice!"
    assert visible(render("![not an image] and ![open")) == "![not an image] and ![open"


def test_bracketed_text_that_is_no_link_renders_its_markdown():
    out = render("[`x`] and [**y**] z")
    assert visible(out) == "[x] and [y] z"
    assert ui.CYAN in out and ui.BOLD in out


def test_link_split_across_deltas_is_invariant():
    s = "go ([toms.com](https://x.com/y)) now"
    ref = visible(render(s))
    assert ref == "go (toms.com) now"
    for cut in range(len(s) + 1):
        md = MarkdownStream(color=True)
        assert visible(md.feed(s[:cut]) + md.feed(s[cut:]) + md.flush()) == ref


# star and fence lines whose reading waits on text a later delta may carry, with what each shows
_HELD_DECISIONS = {
    "run rm *.tmp in the dir\n": "run rm *.tmp in the dir\n",
    "ls *.py and *.txt\n": "ls *.py and *.txt\n",
    "use glob **/*.py here\n": "use glob **/*.py here\n",
    "2 ** 3 and 4 ** 5\n": "2 ** 3 and 4 ** 5\n",
    "run *.py and `*.txt` now\n": "run *.py and *.txt now\n",
    "*foo_ bar": "*foo_ bar",
    "*foo_ bar*": "foo_ bar",
    "**unclosed\nnext": "**unclosed\nnext",
    "***x": "***x",
    "**bold** plain": "bold plain",
    "an *italic* word": "an italic word",
    "***both***": "both",
    "*a **b** c*": "a b c",
    "3 * 4 = 12": "3 * 4 = 12",
    "*a\nb*": "*a\nb*",
    "**a\nb**": "**a\nb**",
    "*a b** c": "*a b** c",
    "ls *.py and a** b\n": "ls *.py and a** b\n",
    "call f(*args) and g(*args) too\n": "call f(*args) and g(*args) too\n",
    "call f(**kwargs) and g(**kwargs) too\n": "call f(**kwargs) and g(**kwargs) too\n",
    "**kwargs and **options are dicts\n": "**kwargs and **options are dicts\n",
    "**Note:**text": "**Note:**text",
    "**a ** b** c": "a ** b c",
    "5 **** rating\n": "5 **** rating\n",
    "_italic with **bold** inside it_": "italic with bold inside it",
    "_see `_private_` now\n": "_see _private_ now\n",
    "_a `x_` b_ c\n": "a x_ b c\n",
    "```print(1)``` prints one\nand this line is prose\nso is this\n": "print(1) prints one\nand this line is prose\nso is this\n",
    "  ```a``` b\n": "  a b\n",
    "```a`b\nnext\n": "ab\nnext\n",
    "````a```\nnext\n": "a\nnext\n",
    "```py\ncode\n```\ndone": "│ code\ndone",
    "```\nx\n```py\n```\ndone": "│ x\n│ ```py\ndone",
    "~~~\nrm *.tmp and *x*\n~~~\ndone": "│ rm *.tmp and *x*\ndone",
    "~~~a`b\nx\n~~~\n": "│ x\n",
    "~~~~md\n```\n~~~\n~~~~\n": "│ ```\n│ ~~~\n",
    "```\n~~~\n```\n": "│ ~~~\n",
    "~~ not a fence\n": "~~ not a fence\n",
    "_a b _\nc_": "_a b _\nc_",
    "[label\nnext": "[label\nnext",
    "[a](b\nnext": "a\nnext",
    "[`a`](b) c\n": "a c\n",
    "x ![alt *y*](z) w": "x alt y w",
    "end!": "end!",
    "![no link\nnext": "![no link\nnext",
    "[**b**] c": "[b] c",
    "a [b*](c) d*": "a b* d*",
    "  | x\nnext\n": "  | x\nnext\n",
    "| a \\| b | c |\n|---|---|\n| 1 | 2 |\n": "a | b │ c\n──────┼──\n1     │ 2\n",
    # only spaces and tabs may follow a closer
    "```\nx\n```\t\ndone": "│ x\ndone",
    "```\nx\n```\ty\n```\ndone": "│ x\n│ ```\ty\ndone",
    # a mark inside a link's label or destination closes nothing outside it
    "a _total, see [x](u/A_(b)) c\n": "a _total, see x c\n",
    "rm *.tmp, see [x](u/a*b) c\n": "rm *.tmp, see x c\n",
    "f(**kw), see [x](u/a**b)": "f(**kw), see x",
    "*a [b* c](u) d": "*a b* c d",
    "*a [b* c] d": "*a [b* c] d",
    "*a [b c* d": "a [b c d",
    # a closer is judged by the source before it, whatever of that shows
    "*a [b ](u)* c": "a b  c",
    "**a `b `** c": "a b  c",
    "_a **_ b** c": "a  b c",
    # a tab counts to the next multiple of four
    "1. a\n\t```py\n\tb[c](d)\n\t```\n": "1. a\n    │ b[c](d)\n",
    "- a\n\t- b\n": "• a\n    • b\n",
    "  ```\n\tx\n\t```\n": "  │   x\n",
    "-\ta\n2.\tb\n#\tc\n>\td\n": "• a\n2. b\nc\n│ d\n",
    "\t| x\nnext\n": "    | x\nnext\n",
}


def test_held_star_and_fence_decisions_are_chunk_invariant():
    for s, shown in _HELD_DECISIONS.items():
        ref = render(s)
        assert visible(ref) == shown, s
        for cut in range(len(s) + 1):
            assert render(s[:cut], s[cut:]) == ref, (s, cut)


def test_held_star_and_fence_decisions_survive_two_cuts():
    for s, shown in _HELD_DECISIONS.items():
        ref = render(s)
        assert visible(ref) == shown, s
        for first in range(len(s) + 1):
            for second in range(first, len(s) + 1):
                assert render(s[:first], s[first:second], s[second:]) == ref, (s, first, second)


def test_an_opener_is_taken_only_with_its_closer():
    # a style still on at the last word is an opener whose closer one rule found and another refused
    parts = ("a", " ", ".", "*", "**", "_", "`b `", "[c ](*)")
    for line in map("".join, itertools.product(parts, repeat=4)):
        before_last_word = render(line + " z").rsplit("z", 1)[0]
        assert "\033[" not in before_last_word.rsplit(ui.RESET, 1)[-1], line


def test_brackets_that_never_close_are_text_however_many():
    assert visible(render("[" * 2000)) == "[" * 2000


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


def test_wrapped_header_keeps_its_indent():
    # a heading hangs under its own indent, so a continuation holds the column
    lines = visible(_wrap("  ### An indented heading long enough to wrap\n", 40)).split("\n")
    assert len(lines) > 2
    assert all(line.startswith("  ") for line in lines[:2])


def test_wrapped_quote_keeps_its_gutter():
    # the gutter marks the block, so a continuation without it reads as the end
    lines = visible(_wrap("> a quote that runs on a while and wraps here\n", 40)).split("\n")
    assert len(lines) > 2
    assert all(line.startswith("│ ") for line in lines[:2])


def test_wrapped_indented_quote_keeps_indent_and_gutter():
    lines = visible(_wrap("  > an indented quote that also wraps somewhere\n", 40)).split("\n")
    assert len(lines) > 2
    assert all(line.startswith("  │ ") for line in lines[:2])


def test_an_unbreakable_token_overruns_rather_than_splitting():
    # splitting a bare url is what makes it unclickable; the terminal soft-wraps it
    url = "https://example.com/a/very/long/path/that/never/breaks"
    lines = visible(_wrap(f"see {url} here\n", 40)).split("\n")
    assert url in lines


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
    # a word ending exactly at the width is not followed by a space that pushes the line past it
    lines = visible(_wrap("ab cd", 2)).split("\n")
    assert lines == ["ab", "cd"]
    assert all(len(line) <= 2 for line in lines)


def test_wide_characters_wrap_by_the_cells_they_take():
    # each CJK character takes two terminal cells; counted as one, a line overruns the width and the terminal breaks it
    lines = visible(_wrap("日本語 日本語 日本語 日本語\n", 14)).split("\n")
    assert all(ui.cell_width(line) <= 14 for line in lines)
    assert [line.rstrip() for line in lines[:2]] == ["日本語 日本語", "日本語 日本語"]


def test_a_script_without_spaces_streams_and_wraps():
    text = "これは長い日本語の段落です。" * 3
    md = MarkdownStream(color=True, width=14)
    assert visible(md.feed(text[:8])) == text[:7]  # written as it comes, not held to the paragraph's end
    lines = visible(_wrap(text, 14)).split("\n")
    assert "".join(lines) == text and len(lines) > 1
    assert all(ui.cell_width(line) <= 14 for line in lines)
    assert not any(line.startswith("。") for line in lines)  # punctuation stays with the word before it
    assert all(_wrap(text, 14, cut) == _wrap(text, 14) for cut in range(len(text) + 1))


def test_a_line_never_breaks_inside_a_joined_emoji():
    family = "👨" + chr(0x200D) + "👩" + chr(0x200D) + "👧"
    assert family in visible(_wrap(f"one two three {family} four\n", 16)).split("\n")[1]


def test_code_keeps_its_own_tabs():
    assert visible(render("```\n\tx\n```\n")) == "│ \tx\n"


def test_table_columns_align_by_cells_not_code_points():
    lines = visible(render("| 名前 | n |\n|---|---|\n| apple | 1 |\n")).splitlines()
    # both cells span five columns: 名前 is two wide characters plus one pad
    assert lines[0] == "名前  │ n"
    assert lines[2] == "apple │ 1"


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


_WIDE_TABLE = (
    "| Horizon | Base case | Good case |\n"
    "|---|---|---|\n"
    "| 2 years | choppy markets and sharp rotations as rates move | "
    "inflation falls and profits broaden |\n"
    "| 10 years | diversified equities preserve purchasing power | "
    "major productivity gains arrive |\n"
)


def test_table_fits_the_wrap_width():
    # a table wider than the terminal is hard-wrapped mid-word by it, which destroys the alignment
    for line in visible(_wrap(_WIDE_TABLE, 60)).splitlines():
        assert len(line) <= 60, line


def test_table_shrinks_only_the_columns_that_must_give_ground():
    # 'Horizon' fits at its natural width, so the prose columns pay for the fit.
    header = visible(_wrap(_WIDE_TABLE, 60)).splitlines()[0]
    assert header.startswith("Horizon  │ ")  # sized by '10 years', not shrunk


def test_table_that_fits_keeps_its_natural_columns():
    assert visible(_wrap(_WIDE_TABLE, 200)) == visible(render(_WIDE_TABLE))


def test_an_unbreakable_cell_token_overruns_its_column():
    # The rule prose follows: splitting a bare url is what makes it unclickable.
    url = "https://example.com/a/very/long/path/that/never/breaks"
    assert url in visible(_wrap(f"| a | b |\n|---|---|\n| x | {url} |\n", 30))


def test_style_spanning_a_cell_wrap_reopens_on_the_next_line():
    # the column border resets the terminal, so a continuation must reopen the style or drop it mid-phrase
    out = _wrap("| a | b |\n|---|---|\n| x | **bold text that must wrap here** |\n", 24)
    wrapped = [line for line in out.split("\n") if "bold" in line or "wrap" in line]
    assert len(wrapped) > 1  # the cell really did wrap
    assert all(ui.BOLD in line for line in wrapped)


def test_a_style_open_where_the_last_column_wraps_ends_with_its_line():
    # no border follows the last column, so the open style would run into the next line's first cell
    out = _wrap("| a | b |\n|---|---|\n| plain words that wrap here | **bold text that must wrap** |\n", 30)
    for line in out.split("\n"):
        assert not re.search(r"\033\[(?!0m)[0-9;]*m(?!.*\033\[0m)", line), line


def test_a_header_cell_stays_bold_past_a_code_span():
    before = render("| `x` y | b |\n|---|---|\n| 1 | 2 |\n").split(" y")[0]
    assert before.rindex(ui.BOLD) > before.rindex(ui.RESET)


def test_a_fitted_table_hands_the_caps_leftover_to_the_widest_cut_column():
    # caps of 14 fill 33 of the 34 cells left between borders; the one cell over goes to a cut column, not to waste
    table = "| a | b | c |\n|---|---|---|\n| aaaa bbbb cccc ddddd | eeee ffff gggg hhhhh | short |\n"
    lines = visible(_wrap(table, 40)).splitlines()
    assert len(lines[1]) == 40  # the rule under the header spans the fitted widths and the borders
    assert lines[1].index("┼") == 16  # the first column, widest first on a tie, took it
    assert all(ui.cell_width(line) <= 40 for line in lines)


def test_a_width_narrower_than_the_columns_keeps_their_natural_widths():
    table = "| aa | bb | cc |\n|---|---|---|\n| xx | yy | zz |\n"
    assert visible(_wrap(table, 4)) == visible(render(table))  # it overruns rather than squeezing to nothing


def test_a_style_closed_inside_a_cell_does_not_reopen_on_its_wrap():
    out = _wrap("| a | b |\n|---|---|\n| x | **bold** then plain words that must wrap |\n", 24)
    first, *rest = [line for line in out.split("\n") if "then" in line or "wrap" in line]
    assert ui.BOLD in first and rest and all(ui.BOLD not in line for line in rest)


def test_wrapping_table_is_chunk_invariant():
    s = _WIDE_TABLE + "after\n"
    ref = _wrap(s, 60)
    for cut in range(len(s) + 1):
        assert _wrap(s, 60, cut) == ref


def test_table_chunk_invariant():
    s = "before\n| a | bb |\n|---|---|\n| cc | d |\nafter\n"
    ref = render(s)
    for cut in range(len(s) + 1):
        md = MarkdownStream(color=True)
        assert md.feed(s[:cut]) + md.feed(s[cut:]) + md.flush() == ref


def test_control_bytes_stripped_before_render():
    # neutralized, not beautified: ESC and BEL vanish, so the terminal sees "[31m" as literal text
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
    # an unclosed token holds every later chunk, so dropping the hold at flush would erase the reply's tail
    md = MarkdownStream(color=True)
    out = md.feed("Revenue rose " + _CITE_OPEN + "cite" + _CITE_DELIM + "reuters.com")
    out += md.feed(", beating forecasts.")
    out += md.flush()
    assert "beating forecasts." in visible(out)
    assert _CITE_OPEN not in out and _CITE_CLOSE not in out and _CITE_DELIM not in out


def test_unterminated_citation_releases_in_no_color_mode_too():
    md = MarkdownStream(color=False)
    out = md.feed("a" + _CITE_OPEN + "cite") + md.feed("rest of the message")
    assert "rest of the message" in out + md.flush()


def test_citation_stripped_in_no_color_passthrough():
    md = MarkdownStream(color=False)
    assert md.feed("x" + _cite("src") + "y") == "xy"
    md.flush()


# every construct in one document: a line start classifies on a small lookahead, so a split inside a marker breaks it first
_EVERY_CONSTRUCT = (
    "# Title\n"
    "## Section\n"
    "### Subsection\n"
    "Plain **bold**, *italic*, `code`, a [label](https://x.com/a?b=1) link, a [`styled` one](u) and ![alt](i).\n"
    "Also _underscored_, and _leading_underscore plus __init__ intact.\n"
    "\n"
    "- bullet\n"
    "  - nested\n"
    "      - deep\n"
    "+ plus\n"
    "1. first\n"
    "2) second\n"
    "\n"
    "> a quote that runs on a while\n"
    "\n"
    "```py\n"
    "x = [1, 2]\n"
    "\n"
    "print(x)\n"
    "```\n"
    "\n"
    "1. step\n"
    "   ```sh\n"
    "   ls -la\n"
    "   ```\n"
    "\n"
    "````md\n"
    "```\n"
    "````\n"
    "\n"
    "| a | bb |\n"
    "|---|---|\n"
    "| cc | d |\n"
    "  indented tail with enough words to wrap somewhere\n"
)


def test_every_construct_is_chunk_invariant():
    for width in (None, 28):
        reference = _wrap(_EVERY_CONSTRUCT, width)
        for cut in range(len(_EVERY_CONSTRUCT) + 1):
            assert _wrap(_EVERY_CONSTRUCT, width, cut) == reference, (width, cut)


def test_every_construct_survives_a_split_at_every_pair_of_marker_edges():
    # two boundaries at once: a marker held across one delta must not resolve by state a second split consumed
    edges = [i for i, ch in enumerate(_EVERY_CONSTRUCT) if ch in "\n`|*_-#>. "]
    reference = _wrap(_EVERY_CONSTRUCT, 28)
    for first in edges:
        for second in edges:
            if second > first:
                assert _wrap(_EVERY_CONSTRUCT, 28, first, second) == reference, (first, second)
