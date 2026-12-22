"""Stream rendering: each event's line, controls stripped from model text, one stall notice per silence and never inside a line, and a stream's ends accounted for."""

import base64
import re
import time
from types import SimpleNamespace

import pytest

from minx import ui
from minx.core import events
from minx.settings import Settings


def test_one_silence_gets_one_notice_however_long_it_lasts(capsys):
    ctx = events.StreamContext(Settings())
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    wd.stop()
    assert capsys.readouterr().out.count("·") == 1


def test_a_threshold_past_the_longest_wait_leaves_the_watchdog_running():
    wd = events._StallWatchdog(1e10, events.StreamContext(Settings())).start()
    time.sleep(0.05)
    alive = wd._thread.is_alive()
    wd.stop()
    assert alive


def test_output_rearms_the_notice_for_the_next_silence(capsys):
    ctx = events.StreamContext(Settings())
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    with ctx.lock:  # beat's caller holds the lock, as an event that renders does
        wd.beat()
    time.sleep(0.3)
    wd.stop()
    assert capsys.readouterr().out.count("·") == 2


def test_stall_notice_suppressed_while_text_is_open(capsys):
    ctx = events.StreamContext(Settings())
    ctx.text_open = True
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    wd.stop()
    assert capsys.readouterr().out == ""


def test_stall_notice_suppressed_while_dim_is_open(capsys):
    ctx = events.StreamContext(Settings())
    ctx.dim_open = True
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    wd.stop()
    assert capsys.readouterr().out == ""


def test_the_watchdog_waits_for_an_event_to_finish_rendering(capsys):
    # checked outside the lock, a notice could land between the event's check and its first byte, tearing the line
    ctx = events.StreamContext(Settings())
    with ctx.lock:
        wd = events._StallWatchdog(0.05, ctx).start()
        time.sleep(0.3)
        assert capsys.readouterr().out == ""
        ctx.text_open = True  # the event opened a line before it let go
    time.sleep(0.2)
    wd.stop()
    assert capsys.readouterr().out == ""


def test_the_stall_deck_deals_every_line_before_any_repeats(monkeypatch):
    monkeypatch.setattr(events, "_deck", [])
    dealt = [events._stall_line() for _ in events._STALL_LINES]
    assert sorted(dealt) == sorted(events._STALL_LINES)


def _ctx(tmp_path=None):
    settings = Settings()
    settings.stall_notice_seconds = 0
    if tmp_path is not None:
        settings.out_dir = tmp_path
    return events.StreamContext(settings)


def _completed():
    return SimpleNamespace(type="response.completed", response="final")


@pytest.mark.parametrize(
    "etype", ["response.reasoning_summary_text.delta", "response.code_interpreter_call_code.delta"]
)
def test_reasoning_and_code_deltas_reach_the_terminal_without_controls(etype, capsys):
    # write_dim keeps raw bytes for the shell tee, so these call sites are the only strip model text gets
    ctx = _ctx()
    ctx.settings.show_reasoning = True
    events.render_stream([SimpleNamespace(type=etype, delta="\x1b[2Jx\x9b"), _completed()], ctx)
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x9b" not in out and "[2Jx" in out


@pytest.mark.parametrize(
    ("event", "line"),
    [
        (SimpleNamespace(type="response.output_item.added", item=SimpleNamespace(type="function_call", name="calc")),
         "function call: calc"),
        (SimpleNamespace(type="response.output_item.added", item=SimpleNamespace(type="mcp_call", name="lookup")),
         "MCP call: lookup"),
        (SimpleNamespace(type="response.output_item.added", item=SimpleNamespace(type="web_search_call")), "web search"),
        (SimpleNamespace(type="response.web_search_call.searching"), "searching the web..."),
        (SimpleNamespace(type="response.file_search_call.searching"), "searching files..."),
        (SimpleNamespace(type="response.code_interpreter_call.interpreting"), "interpreting..."),
        (SimpleNamespace(type="response.mcp_call.failed"), "! mcp call failed"),
        (SimpleNamespace(type="response.mcp_list_tools.failed"), "! mcp list tools failed"),
        (SimpleNamespace(type="response.refusal.done", refusal="no"), "! refusal: no"),
        (SimpleNamespace(type="response.queued"), "queued..."),
    ],
)
def test_each_streamed_event_says_its_line(event, line, capsys):
    events.render_stream([event, _completed()], _ctx())
    assert line in capsys.readouterr().out


def test_a_typed_annotation_becomes_the_citation_the_sources_read():
    # the SDK delivers annotations as models, not dicts
    from openai.types.responses.response_output_text import AnnotationURLCitation

    cite = AnnotationURLCitation(type="url_citation", url="https://a.example", title="A", start_index=0, end_index=1)
    ctx = _ctx()
    events.render_stream([SimpleNamespace(type="response.output_text.annotation.added", annotation=cite), _completed()], ctx)
    assert ctx.citations == [{"type": "url_citation", "url": "https://a.example", "title": "A", "start_index": 0, "end_index": 1}]


def test_a_generated_image_is_saved_and_counted(tmp_path, capsys):
    item = SimpleNamespace(type="image_generation_call", result=base64.b64encode(b"png").decode(), id="ig1")
    ctx = _ctx(tmp_path)
    events.render_stream([SimpleNamespace(type="response.output_item.done", item=item), _completed()], ctx)
    assert ctx.saved_images == [str(tmp_path / "ig1.png")]  # what the turn bills images by
    assert (tmp_path / "ig1.png").read_bytes() == b"png"
    assert f"image saved: {tmp_path / 'ig1.png'}" in capsys.readouterr().out


def test_a_finished_message_prints_its_held_tail_and_ends_its_line(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_color", True)
    ctx = _ctx()
    stream = [
        SimpleNamespace(type="response.output_text.delta", delta="waiting *"),
        SimpleNamespace(type="response.output_text.done"),
        _completed(),
    ]
    events.render_stream(stream, ctx)
    out = capsys.readouterr().out
    assert "waiting *" in out and out.endswith("\n")  # the tail came out with its message, before the status lines that follow
    assert ctx.text_open is False


def _rows(monkeypatch, capsys, width, *messages):
    """The visible rows a response's messages take on a color terminal of that width."""
    monkeypatch.setattr(ui, "_color", True)
    monkeypatch.setattr(ui, "wrap_width", lambda: width)
    stream = []
    for text in messages:
        stream += [SimpleNamespace(type="response.output_text.delta", delta=text),
                   SimpleNamespace(type="response.output_text.done")]
    events.render_stream([*stream, _completed()], _ctx())
    return re.sub(r"\033\[[0-9;]*m", "", capsys.readouterr().out).splitlines()


def test_the_first_row_leaves_room_for_the_reply_prefix(monkeypatch, capsys):
    words = "aaaa bbbb cccc dddd eeee"
    rows = [row.rstrip() for row in _rows(monkeypatch, capsys, 20, words, words)]
    # the second message prints no prefix, so its first row is a whole one
    assert rows == ["❮ aaaa bbbb cccc", "dddd eeee", "aaaa bbbb cccc dddd", "eeee"]


def test_a_marker_behind_the_reply_prefix_drops_its_extra_spaces(monkeypatch, capsys):
    assert _rows(monkeypatch, capsys, 20, "-   one\n-   two") == ["❮ • one", "• two"]


@pytest.mark.parametrize("text, below", [
    ("| a | b |\n|---|---|\n| 1 | 2 |\n", ["a │ b", "──┼──", "1 │ 2"]),
    ("```py\nif a:\n    b\n```\n", ["│ if a:", "│     b"]),
])
def test_rows_that_must_line_up_start_below_the_prefix(monkeypatch, capsys, text, below):
    rows = _rows(monkeypatch, capsys, 20, text)
    assert rows[:1 + len(below)] == ["❮ ", *below]


def test_a_container_file_cited_twice_is_fetched_once():
    cite = {"type": "container_file_citation", "container_id": "cntr", "file_id": "f1", "filename": "a.csv"}
    added = SimpleNamespace(type="response.output_text.annotation.added", annotation=cite)
    ctx = _ctx()
    assert events.render_stream([added, added, _completed()], ctx) == "final"
    assert ctx.container_files == [("cntr", "f1", "a.csv")]


def test_bad_image_base64_loses_the_image_not_the_turn(tmp_path, capsys):
    item = SimpleNamespace(type="image_generation_call", result="not base64 at all!", id="ig1")
    done = SimpleNamespace(type="response.output_item.done", item=item)
    ctx = _ctx(tmp_path)
    assert events.render_stream([done, _completed()], ctx) == "final"
    assert "could not save image" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == [] and ctx.saved_images == []


def test_a_custom_tool_call_is_labeled_by_its_own_name(capsys):
    added = SimpleNamespace(type="response.output_item.added",
                            item=SimpleNamespace(type="custom_tool_call", name="run_python"))
    events.render_stream([added, _completed()], _ctx())
    assert "run_python requested" in capsys.readouterr().out


def test_a_stream_that_ends_without_a_terminal_event_says_so(capsys):
    assert events.render_stream([], _ctx()) is None
    assert "the stream ended before the response finished" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("ending", "notice"),
    [
        ([], "the stream ended before the response finished"),
        ([SimpleNamespace(type="error", code="x", message="boom")], "stream error x: boom"),
        ([SimpleNamespace(type="response.incomplete", response=SimpleNamespace(incomplete_details=None))],
         "response incomplete"),
        ([SimpleNamespace(type="response.failed", response=SimpleNamespace(error=None))], "response failed"),
    ],
)
def test_a_reply_cut_short_prints_its_held_tail_before_the_notice(monkeypatch, capsys, ending, notice):
    # flushed only on the way out, the tail landed under the notice, off the reply it belongs to
    monkeypatch.setattr(ui, "_color", True)
    cut = SimpleNamespace(type="response.output_text.delta", delta="waiting *")
    events.render_stream([cut, *ending], _ctx())
    lines = capsys.readouterr().out.splitlines()
    assert "waiting *" in lines[0]
    assert notice in lines[1] and len(lines) == 2


def test_a_stream_dying_mid_message_still_prints_its_held_tail(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_color", True)

    def dies():
        yield SimpleNamespace(type="response.output_text.delta", delta="waiting *")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        events.render_stream(dies(), _ctx())
    # the renderer held the "*" to see whether "**" followed; the flush on the way out prints it
    assert capsys.readouterr().out.endswith("waiting *")
