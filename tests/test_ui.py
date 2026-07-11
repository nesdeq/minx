"""Sources-block wrapping helpers."""

from minx import ui


def test_wrapped_lines_hanging_indent():
    lines = ui._wrapped_lines("one two three four five six", 14, "  [1] ", "      ")
    assert lines[0].startswith("  [1] ")
    assert len(lines) > 1
    assert all(line.startswith("      ") for line in lines[1:])


def test_wrapped_lines_keeps_long_url_whole():
    url = "https://example.com/a/very/long/unbreakable/path?x=1&y=2"
    lines = ui._wrapped_lines(url, 20, "  [1] ", "      ")
    assert any(url in line for line in lines)  # never broken mid-token


def test_wrapped_lines_no_width_is_single_line():
    assert ui._wrapped_lines("some title", None, "  [1] ", "      ") == ["  [1] some title"]


def test_hard_wrapped_chunks_long_url_under_indent():
    url = "https://example.com/" + "a" * 100
    lines = ui._hard_wrapped(url, 40, " " * 8)
    assert len(lines) > 1
    assert all(line.startswith(" " * 8) for line in lines)
    assert all(len(line) <= 40 for line in lines)
    assert "".join(line[8:] for line in lines) == url  # nothing lost


def test_hard_wrapped_short_url_single_line():
    assert ui._hard_wrapped("https://x.io", 40, "  ") == ["  https://x.io"]


def test_hard_wrapped_no_width_single_line():
    url = "https://example.com/" + "a" * 100
    assert ui._hard_wrapped(url, None, "  ") == ["  " + url]


def test_print_citations_hangs_wrapped_url(monkeypatch, capsys):
    monkeypatch.setattr(ui, "wrap_width", lambda: 30)
    url = "https://example.com/" + "x" * 40
    ui.print_citations([{"type": "url_citation", "url": url, "title": "Title"}])
    lines = capsys.readouterr().out.splitlines()
    url_lines = [line for line in lines if "http" in line or "xxx" in line]
    assert len(url_lines) > 1
    assert all(line.startswith(" " * 8) for line in url_lines)
    assert "".join(line.strip() for line in url_lines) == url


def test_print_citations_puts_url_on_its_own_line(capsys):
    ui.print_citations([
        {"type": "url_citation", "url": "https://example.com/x", "title": "Example Title"},
    ])
    out = capsys.readouterr().out
    assert "sources:" in out
    assert "[1] Example Title" in out
    # the url sits on a line that carries no title text
    url_lines = [line for line in out.splitlines() if "https://example.com/x" in line]
    assert url_lines and "Example Title" not in url_lines[0]


def test_strip_controls_keeps_tab_and_newline():
    assert ui.strip_controls("a\tb\nc\x1b\x00\x7f") == "a\tb\nc"


def test_line_helpers_strip_escape_sequences(capsys):
    ui.status("s\x1b[2Js")
    ui.info("i\x1b[2Ji")
    ui.warn("w\x1b[2Jw")
    ui.error("e\x1b[2Je")
    out = capsys.readouterr().out
    assert "\x1b[2J" not in out  # a clear-screen can never be injected
    assert "s[2Js" in out and "i[2Ji" in out and "w[2Jw" in out and "e[2Je" in out


def test_show_block_strips_body_and_title(capsys):
    ui.show_block("body\x1b[8mhidden", "title\x1b[2J")
    out = capsys.readouterr().out
    assert "\x1b[8m" not in out and "\x1b[2J" not in out
    assert "body[8mhidden" in out  # what the user reviews is the real bytes


def test_print_citations_strip_web_controlled_fields(capsys):
    ui.print_citations([
        {"type": "url_citation", "url": "https://x.io/\x1b[2J", "title": "T\x1b[31mitle"},
        {"type": "file_citation", "file_id": "f1", "filename": "na\x1b[2Jme.txt"},
    ])
    out = capsys.readouterr().out
    assert "\x1b[2J" not in out and "\x1b[31m" not in out


def test_write_dim_keeps_raw_bytes(capsys):
    # The live shell tee stays raw on purpose: the user approved that
    # program's output, colors included.
    ui.write_dim("\x1b[31mred\x1b[0m")
    assert "\x1b[31m" in capsys.readouterr().out
