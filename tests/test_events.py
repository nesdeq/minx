"""Stream rendering: stall notices fire between lines, never inside one, and a stream's ends are all accounted for."""

import time
from types import SimpleNamespace

import pytest

from minx import ui
from minx.core import events
from minx.settings import Settings


def test_stall_notice_prints_when_no_line_is_open(capsys):
    ctx = events.StreamContext(Settings())
    wd = events._StallWatchdog(0.05, ctx).start()
    time.sleep(0.3)
    wd.stop()
    assert "·" in capsys.readouterr().out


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


def test_a_stream_dying_mid_message_still_prints_its_held_tail(monkeypatch, capsys):
    monkeypatch.setattr(ui, "_color", True)

    def dies():
        yield SimpleNamespace(type="response.output_text.delta", delta="waiting *")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        events.render_stream(dies(), _ctx())
    # the renderer held the "*" to see whether "**" followed; the flush on the way out prints it
    assert capsys.readouterr().out.endswith("waiting *")
