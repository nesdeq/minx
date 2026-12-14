"""Command output filtering: escapes, carriage returns, controls, chunk invariance."""

from __future__ import annotations

import random
import re
import sys
from pathlib import Path

import pytest

from minx.controls import CONTROL_RE, TermFilter, terminal_text
from minx.gtk.termtext import TermText

SWIFT_TERMTEXT = Path(__file__).resolve().parent.parent / "macos" / "Sources" / "MinxKit" / "TermText.swift"


def render(chunks: list[str]) -> str:
    """The text a view shows after the chunks."""
    lines = [""]

    def insert(text: str) -> None:
        for index, piece in enumerate(text.split("\n")):
            if index:
                lines.append("")
            lines[-1] += piece

    def clear_line() -> None:
        lines[-1] = ""

    term = TermText(insert, clear_line)
    for chunk in chunks:
        term.feed(chunk)
    term.finish()
    return "\n".join(lines)


SAMPLE = (
    "\x1b[1;31mred\x1b[0m plain\r\n"
    "\x1b]0;title\x07\x1b]8;;https://x\x1b\\link\x1b]8;;\x1b\\ done\n"
    "10%\r50%\r100%\n"
    "\x1b]0;cut short\nshown\n"
    "\x1b(Bcharset\x1b7saved\x1b8\n"
    "tab\there\x00\x07\x9b" + chr(0x202E) + "tail"
)
EXPECTED = "red plain\nlink done\n100%\n]0;cut short\nshown\ncharsetsaved\ntab\theretail"


def test_escapes_and_controls_are_dropped():
    assert render([SAMPLE]) == EXPECTED


@pytest.mark.parametrize("seed", range(40))
def test_any_chunking_renders_alike(seed):
    rng = random.Random(seed)
    cuts = sorted(rng.sample(range(1, len(SAMPLE)), rng.randint(1, len(SAMPLE) // 2)))
    chunks = [SAMPLE[a:b] for a, b in zip([0, *cuts], [*cuts, len(SAMPLE)], strict=True)]
    assert render(chunks) == EXPECTED


def test_a_split_escape_is_held_until_it_completes():
    term = TermFilter()
    assert term.feed("a\x1b[3") == [("text", "a")]
    assert term.feed("1mb") == [("text", "b")]


def test_a_terminator_split_off_holds_its_whole_string_command():
    term = TermFilter()
    assert term.feed("a\x1b]8;;https://x\x1b") == [("text", "a")]
    assert term.feed("\\link\x1b[0m\x1b") == [("text", "link")]
    assert term.feed("7") == []


def test_an_unterminated_string_command_is_released_as_text_at_the_end():
    term = TermFilter()
    assert term.feed("x\x1b]0;never ends") == [("text", "x")]
    assert term.finish() == [("text", "]0;never ends")]


def test_a_line_break_ends_an_unterminated_string_command():
    # held to the end, a stray introducer would swallow every later line of a live command
    term = TermFilter()
    assert term.feed("x\x1b]0;never") == [("text", "x")]
    assert term.feed(" ends\nlater") == [("text", "]0;never ends\nlater")]
    assert term.feed("\x1b]0;a\nb\x07c") == [("text", "]0;a\nbc")]


@pytest.mark.parametrize(
    ("ending", "shown"),
    [("\x07", "ab"), ("\x1b\\", "ab"), ("\n", "a]0;" + "x" * 40 + "\nb"), ("", "a]0;" + "x" * 40)],
    ids=["bel", "st", "line break", "never ends"],
)
@pytest.mark.parametrize("size", [1, 2, 3, 7, 64])
def test_a_string_command_grown_chunk_by_chunk_ends_as_it_does_whole(ending, shown, size):
    # a chunk that only grows a held string command is not scanned again, so each way it ends must still be seen, a terminator split across chunks too
    text = "a\x1b]0;" + "x" * 40 + ending + ("b" if ending else "")
    term = TermFilter()
    ops = [op for at in range(0, len(text), size) for op in term.feed(text[at:at + size])]
    assert terminal_text(ops + term.finish()) == shown


def test_osc_introducer_is_not_mistaken_for_a_short_escape():
    assert TermFilter().feed("\x1b]0;t") == []


def test_a_terminal_gets_the_text_and_its_carriage_returns_and_nothing_else():
    term = TermFilter()
    assert terminal_text(term.feed("a\x1b[1;1r\x1b]52;c;aGk=\x07b\r\nc\rd\x1b[")) == "ab\nc\rd"
    assert terminal_text(term.finish()) == "["


def test_carriage_return_rewrites_the_line():
    assert render(["downloading 1%\rdownloading 99%\rdone"]) == "done"


def test_crlf_split_across_chunks_is_a_newline():
    assert render(["line\r", "\nnext"]) == "line\nnext"


def test_a_bare_return_before_a_newline_keeps_the_line():
    assert render(["kept\r\n"]) == "kept\n"
    assert render(["kept\r", "\n"]) == "kept\n"


def test_joiners_survive():
    coder = chr(0x1F469) + chr(0x200D) + chr(0x1F4BB)
    assert render([coder]) == coder


def test_one_insert_per_text_operation():
    inserts: list[str] = []
    term = TermText(inserts.append, lambda: inserts.append("<clear>"))
    term.feed("one\ntwo\nthree\r50%\r100%\nend\n")
    assert inserts == ["one\ntwo\nthree", "<clear>", "50%", "<clear>", "100%\nend\n"]


def test_the_macos_filter_strips_the_same_set():
    # the Swift window cannot import the shared set, so its own spelling is compared with it at every code point
    source = SWIFT_TERMTEXT.read_text(encoding="utf-8")
    found = re.search(r'controls = try! NSRegularExpression\(\s*pattern: #"(.*?)"#', source)
    assert found, "TermText.swift no longer spells its control set where this test reads it"
    swift = re.compile(re.sub(r"\\x\{([0-9a-fA-F]+)\}", lambda m: f"\\U{int(m.group(1), 16):08x}", found.group(1)))
    everything = "".join(map(chr, range(sys.maxunicode + 1)))
    assert swift.sub("", everything) == CONTROL_RE.sub("", everything)
