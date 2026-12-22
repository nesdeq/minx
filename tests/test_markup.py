"""The GTK window's markdown: inline Pango markup, safe links, block signatures, list and cell details, language names, and the incremental parse against a full one."""

from __future__ import annotations

import json
import random
import re
from types import SimpleNamespace

import pytest

from minx.gtk import markup


def first_inline(text: str, monospace: str = "Geist Mono") -> str:
    [paragraph] = markup.parse(text)
    return markup.inline(paragraph.children[0], monospace)


def test_inline_styles():
    assert first_inline("**b** *i* _u_ ~~s~~ `c<d>`") == (
        '<b>b</b> <i>i</i> <i>u</i> <s>s</s> '
        '<span font_family="Geist Mono" background="#8080802e">c&lt;d&gt;</span>'
    )


def test_code_in_nested_styles_and_links_uses_the_family_escaped():
    assert first_inline('**`a`** [`b`](https://x)', 'Mono "Q" & Co') == (
        '<b><span font_family="Mono &quot;Q&quot; &amp; Co" background="#8080802e">a</span></b> '
        '<a href="https://x"><span font_family="Mono &quot;Q&quot; &amp; Co" background="#8080802e">b</span></a>'
    )


def test_text_and_raw_html_are_escaped():
    assert first_inline('a & <b>"x"</b>') == "a &amp; &lt;b&gt;&quot;x&quot;&lt;/b&gt;"


def test_single_newlines_stay_line_breaks():
    assert first_inline("one\ntwo  \nthree") == "one\ntwo\nthree"


def test_safe_links_are_links():
    assert first_inline('[a "b"](https://x.y/?q=1&r=2)') == (
        '<a href="https://x.y/?q=1&amp;r=2">a &quot;b&quot;</a>'
    )


@pytest.mark.parametrize("url", ["ftp://x", "relative/path", "irc://x"])
def test_other_link_schemes_render_as_their_label(url):
    assert first_inline(f"[label]({url})") == "label"


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///etc/passwd", "vbscript:x", "data:text/html,x"])
def test_dangerous_targets_never_become_links(url):
    assert "<a" not in first_inline(f"[label]({url})")


def test_an_empty_link_label_shows_its_target():
    assert first_inline("[](mailto:a@b.c)") == '<a href="mailto:a@b.c">mailto:a@b.c</a>'


def test_images_render_as_their_alt_text():
    assert first_inline("![a cat](https://img/cat.png)") == '<a href="https://img/cat.png">a cat</a>'


def test_safe_href_refuses_non_strings_and_bad_urls():
    assert markup.safe_href(None) is None
    assert markup.safe_href("http://[::1") is None


def test_signatures_track_content():
    first = [markup.signature(node) for node in markup.parse("# t\n\npara one")]
    again = [markup.signature(node) for node in markup.parse("# t\n\npara one")]
    grown = [markup.signature(node) for node in markup.parse("# t\n\npara one two")]
    assert first == again
    assert first[0] == grown[0]
    assert first[1] != grown[1]


def test_signatures_see_a_paragraph_turn_into_a_table():
    before = markup.parse("| a | b |")
    after = markup.parse("| a | b |\n|---|--:|\n| 1 | 2 |")
    assert before[0].type == "paragraph"
    assert after[0].type == "table"
    assert markup.signature(before[0]) != markup.signature(after[0])


def test_a_grown_block_keeps_its_kind_and_a_list_that_turns_loose_its_items():
    [short], [grown] = (markup.parse(text) for text in ("3. a\n4. b", "3. a\n4. b\n\n5. c"))
    before, after = markup.signature(short), markup.signature(grown)
    assert before.kind == after.kind
    assert after.children[:2] == before.children
    assert markup.signature(*markup.parse("4. a")).kind != before.kind  # it would number its items otherwise


def test_ordered_list_numbering():
    [plain] = markup.parse("1. a\n1. b")
    [started] = markup.parse("7) a\n8) b")
    assert markup.ordered_start(plain) == 1
    assert markup.ordered_start(started) == 7
    assert [item.markup for item in started.children] == [")", ")"]


def test_cell_alignment():
    [table] = markup.parse("| l | c | r | d |\n|:--|:-:|--:|---|\n| 1 | 2 | 3 | 4 |")
    header = table.children[0].children[0]
    assert [markup.cell_xalign(cell) for cell in header.children] == [0.0, 0.5, 1.0, 0.0]


@pytest.mark.parametrize(
    ("info", "language"),
    [("py", "python3"), ("Python extra", "python3"), ("bash", "sh"), ("rust", "rust"), ("", "")],
)
def test_fence_languages(info, language):
    assert markup.fence_language(info) == language


@pytest.mark.parametrize(
    ("title", "language"),
    [
        ("python", "python3"),
        ("shell", "sh"),
        ("apply_patch update_file a.py", "diff"),
        ("create_tool: create weather", "python3"),
        ("MCP docs -> search", "json"),
        ("job 3 (exit 0, 2s)", None),
    ],
)
def test_block_languages(title, language):
    assert markup.block_language(title) == language


def test_block_languages_follow_the_titles_the_harness_shows(monkeypatch, tmp_path):
    # executors and usertools build these titles; one reworded there would drop the window's highlighting with every gate green
    from minx import ui
    from minx.settings import Settings
    from minx.tools import executors, usertools

    shown: list[str] = []
    monkeypatch.setattr(ui, "show_block", lambda body, title: shown.append(title))
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "no")
    usertools.configure(tmp_path)
    tool = {"name": "t", "description": "d", "parameters_json": '{"type": "object"}', "python_code": "def run(args):\n    return ''\n"}
    calls = [
        SimpleNamespace(type="custom_tool_call", call_id="c", name="run_python", input="print(1)"),
        SimpleNamespace(type="shell_call", call_id="c",
                        action=SimpleNamespace(commands=["ls"], timeout_ms=None, max_output_length=None)),
        SimpleNamespace(type="apply_patch_call", call_id="c",
                        operation=SimpleNamespace(type="update_file", path=str(tmp_path / "a.py"), diff="")),
        SimpleNamespace(type="mcp_approval_request", id="m", server_label="docs", name="search", arguments="{}"),
        SimpleNamespace(type="function_call", call_id="c", name="create_tool", arguments=json.dumps(tool)),
    ]
    for call in calls:
        executors._execute(call, Settings())
    assert [markup.block_language(title) for title in shown] == ["python3", "sh", "diff", "json", "python3"]


GROWING = [
    (
        "# Title\n\nSome *text* and a [link][ref], then a list:\n\n- one\n- two\n\n  still two\n\n"
        "```py\nprint(1)\n```\n\n| a | b |\n|---|--:|\n| 1 | **2** |\n\nSetext\n===\n\n"
        "> quoted\nlazy line\n\n1. first\n2. second\n\n    indented code\n\n---\n\n[ref]: https://late.example\n\nend"
    ),
    "[early]: https://early.example\n\nuses [early] and [late]\n\npara\n\n[late]: https://late.example 'a title'\n\nmore",
    "a line\r\nthen a CR\rthen a NUL\0 and\n\n- tight\n- list\n\n- loose\n\n- list\n\n``` unclosed\ncode keeps going",
    "para one\nstill one\n\n| a |\n|---|\n\ntext [x]\n\n> [x]: https://in.quote\n\ntail",
]


@pytest.mark.parametrize("text", GROWING)
@pytest.mark.parametrize("step", [1, 7, 64])
def test_an_incremental_parse_gives_what_a_full_parse_does_at_every_length(text, step):
    parse = markup.IncrementalParse()
    for end in [*range(step, len(text), step), len(text)]:
        partial = text[:end]
        assert [sig for _, sig in parse.blocks(partial)] == [markup.signature(node) for node in markup.parse(partial)], end


FRAGMENTS = [
    "plain text", "*em* **strong** ~~gone~~ `code`", "[l] and [m]", "[l]: https://l.example",
    "[m]: https://m.example 'a title", "an ending'", "- item", "  nested under it", "1. first", "2) second",
    "> quoted", "lazy", "```", "```py", "    indented", "| a | b |", "|---|--:|", "| 1 | 2 |", "===", "---",
    "***", "# heading", "## heading ##", "", "", "", "\\", "<b>raw</b>", "a\0b",
]


@pytest.mark.parametrize("seed", range(60))
def test_an_incremental_parse_holds_for_random_documents_and_chunks(seed):
    rng = random.Random(seed)
    text = "".join(rng.choice(FRAGMENTS) + rng.choice(("\n", "\n", "\r\n", "\r")) for _ in range(rng.randint(5, 60)))
    parse = markup.IncrementalParse()
    end = 0
    while end < len(text):
        end = min(len(text), end + rng.randint(1, 24))
        partial = text[:end]
        assert [sig for _, sig in parse.blocks(partial)] == [markup.signature(node) for node in markup.parse(partial)], (seed, end)


def test_closed_blocks_are_not_parsed_again():
    parse = markup.IncrementalParse()
    # c starts on a complete line after a blank one, so a and b are closed; d's line is still being written
    first = parse.blocks("a\n\nb\n\nc\n\nd")
    again = parse.blocks("a\n\nb\n\nc\n\nd and more")
    assert all(later is earlier for (later, _), (earlier, _) in zip(again[:2], first[:2], strict=True))
    assert again[2][0] is not first[2][0]
    # a text that does not extend the last one starts over
    assert [sig for _, sig in parse.blocks("other\n\ntext")] == [markup.signature(n) for n in markup.parse("other\n\ntext")]


MARKUP_CASES = [
    "**bold *nested* `code`** [x](https://a?b=<c>&d='e') ~~s~~ <i>raw</i>",
    "*unclosed **mixed_ \\* \\_ &amp; &#x27; " + chr(0x202E),
    "| a | **b** |\n|---|---|\n| `|` | [l](https://x) |",
]


@pytest.mark.parametrize("text", MARKUP_CASES)
def test_markup_parses_in_pango(text):
    gi = pytest.importorskip("gi")
    gi.require_version("Pango", "1.0")
    from gi.repository import Pango

    for node in markup.parse(text):
        for inline in (n for n in node.walk() if n.type == "inline"):
            text = markup.inline(inline, 'Mono "Q" & Co')
            # links are GtkLabel's own markup; the label hands Pango spans in their place
            spans = re.sub(r'<a href="[^"]*">', "<span>", text).replace("</a>", "</span>")
            Pango.parse_markup(spans, -1, "\0")
