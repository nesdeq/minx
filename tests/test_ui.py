"""Sources-block wrapping helpers."""

from minx import ui


def test_wrapped_lines_hanging_indent():
    lines = ui._wrapped_lines("one two three four five six", 14, "  [1] ", "      ")
    assert lines[0].startswith("  [1] ")
    assert len(lines) > 1
    assert all(l.startswith("      ") for l in lines[1:])


def test_wrapped_lines_keeps_long_url_whole():
    url = "https://example.com/a/very/long/unbreakable/path?x=1&y=2"
    lines = ui._wrapped_lines(url, 20, "  [1] ", "      ")
    assert any(url in l for l in lines)  # never broken mid-token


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
    url_lines = [l for l in lines if "http" in l or "xxx" in l]
    assert len(url_lines) > 1
    assert all(l.startswith(" " * 8) for l in url_lines)
    assert "".join(l.strip() for l in url_lines) == url


def test_print_citations_puts_url_on_its_own_line(capsys):
    ui.print_citations([
        {"type": "url_citation", "url": "https://example.com/x", "title": "Example Title"},
    ])
    out = capsys.readouterr().out
    assert "sources:" in out
    assert "[1] Example Title" in out
    # the url sits on a line that carries no title text
    url_lines = [l for l in out.splitlines() if "https://example.com/x" in l]
    assert url_lines and "Example Title" not in url_lines[0]
