"""Widgets on a real display: streamed markdown, chat routing, gates, composer, settings."""

from __future__ import annotations

import gc
import json
import random
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import ClassVar

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")

from gi.repository import Adw, Gdk, GLib, GObject, Gtk  # noqa: E402

if not Gtk.init_check():
    pytest.skip("no display", allow_module_level=True)
Adw.init()

from minx import bridge  # noqa: E402
from minx.core import conversation, engine  # noqa: E402
from minx.gtk import (  # noqa: E402
    APP_ID,
    APP_NAME,
    chat,
    dialogs,
    markdown,
    markup,
    widgets,
    window,
)
from minx.gtk.composer import Composer  # noqa: E402
from minx.gtk.settings import SettingsPanel  # noqa: E402
from minx.gtk.widgets import CodeView, Remeasure, TermView  # noqa: E402
from minx.settings import McpServer, Settings  # noqa: E402


def children(widget: Gtk.Widget) -> list[Gtk.Widget]:
    found = []
    child = widget.get_first_child()
    while child is not None:
        found.append(child)
        child = child.get_next_sibling()
    return found


def descendants(widget: Gtk.Widget) -> list[Gtk.Widget]:
    found = []
    for child in children(widget):
        found.append(child)
        found.extend(descendants(child))
    return found


def drain() -> None:
    """Runs every source that is ready now, the idle renders included."""
    context = GLib.MainContext.default()
    while context.iteration(False):
        pass


def run_until(done, failure, seconds=5.0) -> None:
    """Runs the main loop, its frames and animations included, until done answers yes."""
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
    assert done(), failure


def test_streamed_markdown_grows_blocks_in_place():
    view = markdown.MarkdownView()
    view.feed("Hello")
    drain()
    [paragraph] = children(view)
    assert isinstance(paragraph, Gtk.Label)
    view.feed(" **world**")
    drain()
    assert children(view) == [paragraph]
    assert paragraph.get_label() == "Hello <b>world</b>"
    view.feed("\n\n```py\nprint(1)")
    drain()
    first, code = children(view)
    assert first is paragraph
    assert isinstance(code, CodeView)
    view.feed("\nprint(2)")
    drain()
    assert children(view)[1] is code
    assert code.buffer.text == "print(1)\nprint(2)"
    assert code.buffer.get_language().get_id() == "python3"
    view.feed("\n```\n\n- a\n- b\n\n3. c\n1. d")
    drain()
    blocks = children(view)
    assert blocks[:2] == [paragraph, code]
    assert len(blocks) == 4
    markers = [child.get_label() for child in descendants(blocks[3]) if "list-marker" in child.get_css_classes()]
    assert markers == ["3.", "4."]


def test_a_paragraph_that_becomes_a_table_is_rebuilt():
    view = markdown.MarkdownView()
    view.feed("| a | b |")
    drain()
    assert isinstance(children(view)[0], Gtk.Label)
    view.feed("\n|:--|--:|\n| 1 | **2** |")
    drain()
    [grid] = children(view)
    assert isinstance(grid, Gtk.Grid)
    labels = [grid.get_child_at(column, 2) for column in range(2)]
    assert [label.get_label() for label in labels] == ["1", "<b>2</b>"]
    assert [label.get_xalign() for label in labels] == [0.0, 1.0]
    assert isinstance(grid.get_child_at(0, 1), Gtk.Separator)


@pytest.mark.parametrize(
    ("text", "more"),
    [
        ("1. one\n   ```py\n   x = 1\n   ```\n2. two", " grows\n\n3. three, so the list turns loose\n   - nested"),
        ("> quoted\n>\n> - an item", " grows\n>\n> after it"),
        ("| a | b |\n|---|---|\n| 1 | 2", "2 |\n| 3 | 4 |"),
    ],
    ids=["list", "quote", "table"],
)
def test_a_growing_container_keeps_every_widget_it_already_shows(text, more):
    view = markdown.MarkdownView(text)
    before = descendants(view)
    view.feed(more)
    view.finish()
    after = descendants(view)
    assert [widget for widget in before if widget not in after] == []
    assert len(after) > len(before)


def shown(widget: Gtk.Widget) -> tuple:
    """What a widget and those in it show, to compare two trees."""
    if isinstance(widget, CodeView):
        language = widget.buffer.get_language()
        return "code", language and language.get_id(), widget.buffer.text
    if isinstance(widget, Gtk.Label):
        return "label", widget.get_label(), widget.get_xalign(), sorted(widget.get_css_classes())
    if isinstance(widget, Gtk.Grid):
        return "grid", sorted((tuple(widget.query_child(child)), shown(child)) for child in children(widget))
    return type(widget).__name__, sorted(widget.get_css_classes()), [shown(child) for child in children(widget)]


STREAMED_LINES = [
    "- item", "- ", "  - nested", "    deeper", "7. seven", "1) one", "> quoted", "> - in a quote", ">", "lazy", "```py", "print(1)",
    "```", "  ```", "  code", "| a | b |", "|---|--:|", "| 1 | **2** |", "> | c |", "> |---|", "# heading", "===", "---", "", "", "",
]


@pytest.mark.parametrize("seed", range(40))
def test_a_streamed_document_shows_what_its_whole_text_does_at_every_step(seed):
    rng = random.Random(seed)
    text = "\n".join(rng.choice(STREAMED_LINES) for _ in range(rng.randint(4, 16)))
    view = markdown.MarkdownView()
    while len(view.text) < len(text):
        view.feed(text[len(view.text):][: rng.randint(1, 9)])
        view.finish()
        assert shown(view) == shown(markdown.MarkdownView(view.text)), view.text


def test_a_code_view_taken_out_of_a_reply_is_freed():
    # its language line grew, so the block was built anew; a cycle Python's collector cannot see would keep every one built before
    view = markdown.MarkdownView("```p")
    [code] = children(view)
    found = code.weak_ref(), code.buffer.weak_ref()  # GObject's own: a widget can outlive the Python object that wraps it
    del code
    view.feed("y\nx = 1")
    view.finish()
    drain()
    gc.collect()
    assert [gone() for gone in found] == [None, None]


def test_finish_renders_without_waiting_for_idle():
    view = markdown.MarkdownView()
    view.feed("> quoted *text*")
    view.finish()
    [quote] = children(view)
    assert "md-quote" in quote.get_css_classes()


def test_labels_accept_the_link_markup():
    [paragraph] = markup.parse("see [the \"docs\"](https://x.y/?a=1&b='2') & **more** <i> `code`")
    label = Gtk.Label()
    label.set_markup(markup.inline(paragraph.children[0], widgets.monospace_family()))
    assert label.get_text() == 'see the "docs" & more <i> code'


def test_text_given_up_front_renders_at_once():
    view = markdown.MarkdownView("# Title\n\n---")
    heading, rule = children(view)
    assert "title-2" in heading.get_css_classes()
    assert isinstance(rule, Gtk.Separator)


def test_markdown_takes_gnome_fonts_and_follows_the_monospace_family_while_shown(monkeypatch):
    styles = Adw.StyleManager.get_default()
    view = markdown.MarkdownView("a `b`")
    assert "document" in view.get_css_classes()
    [paragraph] = children(view)
    assert f'font_family="{markup.escape(widgets.monospace_family())}"' in paragraph.get_label()

    monkeypatch.setattr(markdown, "monospace_family", lambda: "Other Mono")
    styles.notify("monospace-font-name")
    assert children(view) == [paragraph]  # not shown, so not watching
    view._mapped(view)
    [shown] = children(view)
    assert shown is not paragraph
    assert 'font_family="Other Mono"' in shown.get_label()
    view.feed(" `c`")
    drain()
    assert children(view) == [shown]
    assert shown.get_label().count('font_family="Other Mono"') == 2

    monkeypatch.setattr(markdown, "monospace_family", lambda: "Third Mono")
    styles.notify("monospace-font-name")
    [changed] = children(view)
    assert 'font_family="Third Mono"' in changed.get_label()
    view._unmapped(view)
    monkeypatch.setattr(markdown, "monospace_family", lambda: "Fourth Mono")
    styles.notify("monospace-font-name")
    assert children(view) == [changed]


class Recorded:
    def __init__(self) -> None:
        self.answers: list[tuple[int, str]] = []
        self.opened: list[str] = []
        self.shown = 0

    def view(self) -> chat.ChatView:
        return chat.ChatView(
            lambda gate, value: self.answers.append((gate, value)),
            self.opened.append,
            self._show,
        )

    def _show(self) -> None:
        self.shown += 1


def test_chat_routes_streams_lines_and_splits():
    view = Recorded().view()
    view.delta("a")
    view.split()  # minx ends the line before a line of its own
    view.out("status", "s1")
    view.out("status", "s2")
    view.delta("b")
    view.split()
    view.out("warn", "w")
    view.out("warn", "w2")
    rows = children(view)
    assert [type(row).__name__ for row in rows] == ["MarkdownView", "LineRow", "MarkdownView", "LineRow", "LineRow"]
    assert rows[1]._label.get_text() == "s1\ns2"


def test_a_line_from_another_thread_leaves_the_reply_whole():
    # a job's end or a memory warning can land mid-reply; a reply split there would render a fence as two documents
    view = Recorded().view()
    view.reply()
    view.delta("```py\nprint(1)")
    view.out("status", "job 1 finished (exit 0)")
    view.out("status", "and another line")
    view.delta("\nprint(2)\n```\n")
    view.split()
    reply, line = children(view)
    assert reply.text == "```py\nprint(1)\nprint(2)\n```\n"
    assert line._label.get_text() == "job 1 finished (exit 0)\nand another line"
    [code] = children(reply)
    assert code.buffer.text == "print(1)\nprint(2)"


def test_lines_merge_only_into_a_line_row_of_their_kind():
    view = Recorded().view()
    view.dim("status", "streamed under an unexpected kind")
    view.out("status", "a line")
    view.out("status", "another")
    stream, line = children(view)
    assert isinstance(stream, TermView)
    assert line._label.get_text() == "a line\nanother"


def test_a_gate_joins_the_block_it_reviews():
    recorded = Recorded()
    view = recorded.view()
    view.block("shell", "ls -la\n")
    view.confirm(1, "run 1 shell command(s)?", ["yes", "background", "no"])
    [block] = children(view)
    buttons = [child for child in descendants(block) if isinstance(child, Gtk.Button) and child.get_label()]
    assert [button.get_label() for button in buttons] == ["Run", "Run in Background", "Decline"]
    buttons[1].emit("clicked")
    assert recorded.answers == [(1, "background")]
    assert not buttons[1].get_parent().get_sensitive()
    view.confirm_end(1, "background")
    assert "Sent to the background" in [
        child.get_label() for child in descendants(block) if isinstance(child, Gtk.Label)
    ]
    view.out("status", "later")
    view.confirm(2, "allow?", ["yes", "no"])
    assert isinstance(children(view)[-1], chat.ApprovalBar)
    view.retract_gates()
    assert "Interrupted" in [
        child.get_label() for child in descendants(children(view)[-1]) if isinstance(child, Gtk.Label)
    ]
    view.confirm_end(2, "no")


def minimum_width(widget: Gtk.Widget) -> int:
    return widget.measure(Gtk.Orientation.HORIZONTAL, -1)[0]


def test_gates_and_dividers_wrap_rather_than_widen_the_window():
    bar = chat.ApprovalBar("run 1 shell command(s)?", ["yes", "background", "no"], lambda _value: None)
    buttons = [child for child in descendants(bar) if isinstance(child, Gtk.Button)]
    in_a_row = sum(button.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for button in buttons)
    assert max(map(minimum_width, buttons)) <= minimum_width(bar) < in_a_row
    bar.resolve("background")
    result = [child for child in descendants(bar) if isinstance(child, Gtk.Label)][-1]
    assert result.get_label() == "Sent to the background"
    assert result.get_wrap()
    divider = chat.DividerRow("minx restarted, in a fresh session")
    label = next(child for child in children(divider) if isinstance(child, Gtk.Label))
    assert minimum_width(divider) < label.measure(Gtk.Orientation.HORIZONTAL, -1)[1]


def test_shell_output_stays_with_its_command():
    view = Recorded().view()
    view.shell_start("pip install x")
    view.dim("shell", "\x1b[32m10%\r")
    view.out("status", "job 1 finished")
    view.dim("shell", "100%\ndone")
    view.shell_end({"type": "exit", "exit_code": 0}, False)
    view.dim("shell", "late")
    shell, status, late = children(view)
    assert isinstance(shell, chat.ShellRow)
    assert shell._output.text == "100%\ndone"
    assert shell._outcome.get_text() == "exit 0"
    assert isinstance(status, chat.LineRow)
    assert isinstance(late, TermView)


def test_a_shell_command_minx_left_behind_stops_spinning():
    view = Recorded().view()
    view.shell_start("sleep 60")
    view.dim("shell", "partial")
    view.end_shell()
    [shell] = children(view)
    assert shell._outcome.get_text() == "minx exited"
    assert not shell._spinner.get_visible()
    assert shell._output.text == "partial"
    view.end_shell()  # nothing left to end
    view.shell_end({"type": "exit", "exit_code": 0}, False)
    assert shell._outcome.get_text() == "minx exited"


def test_reasoning_streams_into_one_row_per_part():
    view = Recorded().view()
    view.dim("reasoning", "**Plan**")
    view.dim("reasoning", " more")
    view.split()
    view.dim("reasoning", "next")
    view.dim("code", "print(1)")
    first, second, code = children(view)
    assert isinstance(first, chat.ReasoningRow)
    assert first.view.text == "**Plan** more"
    assert isinstance(second, chat.ReasoningRow)
    assert isinstance(code, CodeView)


def test_stderr_notices_count_up_until_something_else_happens():
    recorded = Recorded()
    view = recorded.view()
    view.stderr_notice()
    view.stderr_notice()
    view.out("info", "x")
    view.stderr_notice()
    rows = children(view)
    assert rows[0]._label.get_text() == "minx wrote to stderr (2 chunks)"
    assert rows[2]._label.get_text() == "minx wrote to stderr (1 chunk)"
    next(child for child in descendants(rows[0]) if isinstance(child, Gtk.Button)).emit("clicked")
    assert recorded.shown == 1


def test_citations_images_users_and_dividers():
    recorded = Recorded()
    view = recorded.view()
    view.user("hi", ["/pictures/cat.png"])
    view.user("/tokens", command=True)
    view.citations([{"url": "https://a.b/?x=1&y=2", "title": "A <b>"}, {"url": "javascript:x", "title": "J"}], ["f.pdf"])
    view.image("/nonexistent/image.png")
    view.divider("fresh")
    user, command, sources, image, divider = children(view)
    assert "user-bubble" in user.get_css_classes()
    assert "command-bubble" in command.get_css_classes()
    labels = [child.get_label() for child in descendants(sources) if isinstance(child, Gtk.Label)]
    assert labels == [
        "Sources",
        '1. <a href="https://a.b/?x=1&amp;y=2">A &lt;b&gt;</a>',
        "2. J",
        "Files cited: f.pdf",
    ]
    next(child for child in descendants(image) if isinstance(child, Gtk.Button)).emit("clicked")
    assert recorded.opened == ["/nonexistent/image.png"]
    assert isinstance(divider, chat.DividerRow)


@pytest.mark.parametrize(
    ("outcome", "interrupted", "text"),
    [
        ({"type": "exit", "exit_code": 2}, False, "exit 2"),
        ({"type": "exit", "exit_code": 130}, True, "interrupted (exit 130)"),
        ({"type": "timeout"}, False, "timed out"),
        ({"type": "error"}, False, "did not run"),
        ({}, False, "did not run"),
    ],
)
def test_outcome_text(outcome, interrupted, text):
    assert chat.outcome_text(outcome, interrupted) == text


def press(composer: Composer, keyval: int, state: Gdk.ModifierType = Gdk.ModifierType.NO_MODIFIER_MASK) -> bool:
    return composer._key(None, keyval, 0, state)


def taking(sent: list[str]):
    """A send handler that records the message and takes it, as a window that can run it does."""

    def take(_composer: Composer, text: str) -> bool:
        sent.append(text)
        return True

    return take


def test_composer_sends_and_walks_history():
    composer = Composer()
    sent: list[str] = []
    composer.connect("send", taking(sent))
    composer.set_history(["one", "two"])
    assert press(composer, Gdk.KEY_Up)
    assert composer.text == "two"
    assert press(composer, Gdk.KEY_Up)
    assert press(composer, Gdk.KEY_Up)
    assert composer.text == "one"
    assert press(composer, Gdk.KEY_Down)
    assert composer.text == "two"
    assert press(composer, Gdk.KEY_Down)
    assert composer.text == ""
    composer._buffer.set_text("draft")
    assert not press(composer, Gdk.KEY_Up)
    assert not press(composer, Gdk.KEY_Return, Gdk.ModifierType.SHIFT_MASK)
    assert press(composer, Gdk.KEY_Return)
    assert sent == ["draft"]
    assert composer.text == ""
    assert press(composer, Gdk.KEY_Up)
    assert composer.text == "draft"
    composer._buffer.set_text("   ")
    assert press(composer, Gdk.KEY_KP_Enter)
    assert sent == ["draft"]


def test_an_edited_entry_is_a_draft_the_arrows_leave_alone():
    composer = Composer()
    composer.set_history(["one", "two"])
    assert press(composer, Gdk.KEY_Up)
    composer._buffer.insert_at_cursor(" and more")
    assert not press(composer, Gdk.KEY_Down)
    assert not press(composer, Gdk.KEY_Up)
    assert composer.text == "two and more"
    composer._buffer.set_text("")  # emptied by hand, so the next walk starts from the newest entry again
    assert press(composer, Gdk.KEY_Up)
    assert composer.text == "two"


def test_a_message_the_window_refuses_stays_in_the_composer():
    composer = Composer()
    offered: list[str] = []

    def refuse(_composer: Composer, text: str) -> bool:
        offered.append(text)
        return False

    handler = composer.connect("send", refuse)
    composer._buffer.set_text("keep me")
    assert press(composer, Gdk.KEY_Return)
    assert offered == ["keep me"]
    assert composer.text == "keep me"
    composer._buffer.set_text("")
    assert not press(composer, Gdk.KEY_Up)  # the refused text never entered the history
    composer._buffer.set_text("keep me")
    composer.disconnect(handler)
    sent: list[str] = []
    composer.connect("send", taking(sent))
    assert press(composer, Gdk.KEY_Return)
    assert sent == ["keep me"]
    assert composer.text == ""


def test_an_input_method_keeps_enter_and_arrows_while_composing():
    composer = Composer()
    sent: list[str] = []
    composer.connect("send", taking(sent))
    composer.set_history(["earlier"])
    composer._buffer.set_text("ni")
    composer._view.emit("preedit-changed", "你")
    assert not press(composer, Gdk.KEY_Return)
    assert not press(composer, Gdk.KEY_Up)
    assert sent == []
    composer._view.emit("preedit-changed", "")
    assert press(composer, Gdk.KEY_Return)
    assert sent == ["ni"]


def lay_out(widget: Gtk.Widget, width: int) -> None:
    """Gives an unshown widget a width, as a window would, and lets the text views wrap to it."""
    for _ in range(3):  # measure, wrap, re-measure: each pass settles what the last one changed
        widget.allocate(width, widget.measure(Gtk.Orientation.VERTICAL, width)[1], -1, None)
        drain()


def test_the_composer_scrolls_only_once_its_text_outgrows_the_cap():
    composer = Composer()
    scroller = composer._scroller
    assert scroller.get_policy()[1] == Gtk.PolicyType.NEVER
    composer._buffer.set_text("\n".join(f"line {n}" for n in range(12)))
    lay_out(composer, 600)
    assert scroller.get_vadjustment().get_upper() > scroller.get_max_content_height()
    assert scroller.get_policy()[1] == Gtk.PolicyType.AUTOMATIC
    composer._buffer.set_text("one line")
    lay_out(composer, 600)
    assert scroller.get_policy()[1] == Gtk.PolicyType.NEVER
    assert not composer._fitting


def test_a_busy_composer_keeps_the_text_and_offers_stop():
    composer = Composer()
    events: list[str] = []
    composer.connect("send", taking(events))
    composer.connect("stop", lambda _composer: events.append("stop"))
    composer.set_busy(True)
    composer._buffer.set_text("wait")
    assert press(composer, Gdk.KEY_Return)
    assert composer.text == "wait"
    composer._action.emit("clicked")
    assert events == ["stop"]
    composer.set_busy(False)
    composer._action.emit("clicked")
    assert events == ["stop", "wait"]


def test_attachment_chips_detach_by_index():
    composer = Composer()
    detached: list[int] = []
    composer.connect("detach", lambda _composer, index: detached.append(index))
    composer.set_attachments(["/a/one.png", "/b/two.pdf"])
    assert composer._chips.get_visible()
    closes = [child for child in descendants(composer._chips) if isinstance(child, Gtk.Button)]
    closes[1].emit("clicked")
    assert detached == [1]
    composer.set_attachments([])
    assert not composer._chips.get_visible()


# the window's fixtures come from the bridge's own emitter, so a field renamed or dropped there fails here
HELLO = json.loads(json.dumps(bridge.hello()))


def live_state(settings: Settings, **fields) -> dict:
    """The bridge's snapshot of a session under settings, then fields a bare session cannot produce, each one the bridge sends."""
    session = bridge.Session(None)
    session.repl = engine.Repl(
        client=None, settings=settings, state=conversation.StatelessState(), usage=conversation.SessionUsage()
    )
    state = json.loads(json.dumps(session.snapshot()))
    assert set(fields) <= set(state), f"the bridge sends no {sorted(set(fields) - set(state))}"
    return {**state, **fields}


def session_settings() -> Settings:
    settings = Settings(
        model="gpt-9-custom", effort="high", verbosity=None, temperature=0.5, max_output_tokens=1000,
        parallel_tool_calls=False, web_allowed_domains=["a.org"], enabled_tools={"functions", "shell"},
        mcp_servers=[McpServer(label="docs", url="https://d", authorization="t0ken", require_approval="never")],
        out_dir=Path("/home/u/.minx/output/20260916"), log_json=True, yes=True,
        memory_dir=Path("/home/u/.minx"), memory_user="u", cache_key="minx-abc",
    )
    settings.image.quality = "high"
    return settings


STATE = live_state(
    session_settings(),
    history_items=4,
    context_tokens=1234,
    log_path="/home/u/.minx/output/20260916/minx-1.jsonl",
    user_tools=["weather"],
)


def settings_rows(panel: SettingsPanel) -> dict[str, Gtk.Widget]:
    return {
        row.get_title(): row
        for row in descendants(panel)
        if isinstance(row, Adw.PreferencesRow) and row.get_title()
    }


def choose(row: Adw.ComboRow, label: str) -> None:
    """Picks the option shown as label, as a click in the list does."""
    options = row.get_model()
    row.set_selected(next(n for n in range(options.get_n_items()) if options.get_string(n) == label))


def test_settings_follow_state_and_run_commands():
    ran: list[str] = []
    confirmations: list[tuple] = []
    panel = SettingsPanel(
        ran.append,
        lambda on_path: on_path("/docs/a b.pdf"),
        lambda *args: confirmations.append(args),
        lambda path: ran.append(f"open {path}"),
    )
    panel.configure(HELLO)
    panel.sync(STATE)
    assert ran == []
    rows = settings_rows(panel)
    model = rows["Model"]
    assert model.get_selected_item().get_string() == "gpt-9-custom"
    assert rows["Effort"].get_selected_item().get_string() == "high"
    assert rows["Verbosity"].get_selected_item().get_string() == "Model default"
    assert rows["Parallel Tool Calls"].get_selected_item().get_string() == "Off"
    assert rows["Temperature"].get_text() == "0.5"
    assert rows["Max Output Tokens"].get_text() == "1000"
    assert rows["shell"].get_active()
    assert not rows["mcp"].get_active()
    assert rows["file_search"].get_subtitle().endswith("(needs a vector store)")
    assert rows["JSON Wire Log"].get_subtitle() == STATE["log_path"]
    assert not rows["Answer Every Gate"].get_active()
    assert rows["Answer Every Gate"].get_subtitle().endswith("(--yes)")
    assert rows["Web Search Domains"].get_subtitle() == "only a.org"
    assert rows["Thread"].get_subtitle() == "4 items, 1,234 context tokens (no window data for this model)"
    assert "weather" in rows
    assert "docs" in rows

    choose(rows["Effort"], "low")
    choose(rows["Parallel Tool Calls"], "API default")
    rows["shell"].set_active(False)
    rows["Temperature"].set_text("")
    rows["Temperature"].emit("apply")
    rows["Other Model ID"].set_text("")
    rows["Other Model ID"].emit("apply")
    choose(rows["Input Fidelity"], "high")
    rows["Upload a File"].emit("activated")
    rows["Answer Every Gate"].set_active(True)
    assert ran == [
        "/effort low",
        "/set parallel off",
        "/tool shell off",
        "/set temperature off",
        "/image fidelity high",
        "/files add /docs/a b.pdf",
        "/auto on",
    ]

    ran.clear()
    rows["Label"].set_text("my docs")
    rows["URL"].set_text("https://x/y;z")
    rows["Bearer Token (optional)"].set_text("t0k'en")
    rows["Add Server"].emit("activated")
    assert ran == ["/mcp add 'my docs' 'https://x/y;z' auth 't0k'\"'\"'en' approve always"]
    assert rows["Label"].get_text() == ""

    delete = next(child for child in descendants(rows["weather"]) if isinstance(child, Gtk.Button))
    delete.emit("clicked")
    heading, _body, action, on_yes = confirmations[0]
    assert (heading, action) == ("Delete User Tool?", "Delete")
    on_yes()
    assert ran[-1] == "/tool rm weather"

    reset = next(child for child in descendants(rows["Reset All Settings"]) if isinstance(child, Gtk.Button))
    reset.emit("clicked")
    assert ran[-1] == "/tool rm weather"  # nothing runs before the confirmation
    heading, body, action, on_yes = confirmations[1]
    assert (heading, action) == ("Reset All Settings?", "Reset")
    assert "Memory, user tools and this conversation are kept" in body
    on_yes()
    assert ran[-1] == "/set reset"

    ran.clear()
    panel.sync({**STATE, "mcp_servers": [], "user_tools": [], "temperature": None, "effort": None, "auto": True})
    assert ran == []
    rows = settings_rows(panel)
    assert "docs" not in rows
    assert "weather" not in rows
    assert rows["Temperature"].get_text() == ""
    assert rows["Effort"].get_selected_item().get_string() == "Model default"
    assert rows["mcp"].get_subtitle().endswith("(needs a server)")
    assert rows["Answer Every Gate"].get_active()
    assert rows["Answer Every Gate"].get_subtitle() == "shell calls go to the background, every other gate is approved"


def test_a_second_hello_rebuilds_the_panel_rather_than_adding_to_it():
    # every restart of minx says hello again
    ran: list[str] = []
    panel = SettingsPanel(ran.append, lambda _on_path: None, lambda *_args: None, lambda _path: None)
    panel.configure(HELLO)
    panel.sync(STATE)
    once = [row.get_title() for row in descendants(panel) if isinstance(row, Adw.PreferencesRow)]
    panel.configure(HELLO)
    panel.sync(STATE)
    assert [row.get_title() for row in descendants(panel) if isinstance(row, Adw.PreferencesRow)] == once
    assert once.count("Model") == 1
    assert ran == []
    assert settings_rows(panel)["Model"].get_selected_item().get_string() == "gpt-9-custom"


def test_numbers_show_as_minx_holds_them():
    panel = SettingsPanel(lambda _line: None, lambda _on_path: None, lambda *_args: None, lambda _path: None)
    panel.configure(HELLO)
    panel.sync({**STATE, "temperature": 0.123456789, "stall_notice_seconds": 5.0, "auto_compact_threshold": 0.8})
    rows = settings_rows(panel)
    assert rows["Temperature"].get_text() == "0.123456789"
    assert rows["Stall Notice Seconds (0 disables)"].get_text() == "5"
    assert rows["Auto-Compact Fraction (0 disables)"].get_text() == "0.8"


class FakeSettings(GObject.Object):
    gtk_xft_dpi = GObject.Property(type=int, default=0)
    gtk_font_name = GObject.Property(type=str, default="")


class FakeTextView:
    def __init__(self) -> None:
        self.resized = 0
        self.handlers: dict[str, object] = {}
        self.settings = FakeSettings()

    def connect(self, signal: str, handler) -> None:
        self.handlers[signal] = handler

    def get_settings(self) -> FakeSettings:
        return self.settings

    def queue_resize(self) -> None:
        self.resized += 1


def test_text_views_are_measured_again_once_per_burst():
    view = FakeTextView()
    remeasure = Remeasure(view)
    remeasure.request()
    remeasure.request()
    assert view.resized == 0
    drain()
    assert view.resized == 1
    view.handlers["map"](view)
    drain()
    assert view.resized == 2
    view.handlers["unmap"](view)


def test_text_views_are_measured_again_after_a_font_change_while_shown():
    styles = Adw.StyleManager.get_default()
    view = FakeTextView()
    Remeasure(view)
    view.handlers["map"](view)
    drain()
    changes = (
        lambda: view.settings.notify("gtk-xft-dpi"),
        lambda: view.settings.notify("gtk-font-name"),
        lambda: styles.notify("monospace-font-name"),
        lambda: styles.notify("document-font-name"),
    )
    for change in changes:
        change()
        drain()
    assert view.resized == 1 + len(changes)
    view.handlers["unmap"](view)
    for change in changes:
        change()
    drain()
    assert view.resized == 1 + len(changes)


class FakeRemeasure:
    made: ClassVar[list[FakeRemeasure]] = []

    def __init__(self, _view=None) -> None:
        self.requests = 0
        FakeRemeasure.made.append(self)

    def request(self) -> None:
        self.requests += 1


def test_term_and_code_views_ask_for_a_new_measure_when_their_text_changes(monkeypatch):
    monkeypatch.setattr(widgets, "Remeasure", FakeRemeasure)
    FakeRemeasure.made.clear()
    term = TermView()
    term.feed("a\rb")  # insert, clear the line, insert
    assert term.text == "b"
    code = CodeView("x", None, None)
    code.feed("y")
    code.set_text("xyz")
    code.set_text("xyz")
    code.set_text("new")
    assert [made.requests for made in FakeRemeasure.made] == [3, 3]  # the text a view starts with is measured once it is shown


def test_the_chat_follows_new_rows_after_layout_and_only_while_at_the_end():
    view = Recorded().view()
    scroller = chat.ChatScroller(view)
    followed: list[bool] = []
    scroller.scroll_to_end = lambda: followed.append(True)
    scroller._grew()
    scroller._grew()
    assert followed == []
    drain()
    assert followed == [True]
    scroller._sticky = False
    scroller._grew()
    drain()
    assert followed == [True]


MARKUP_PROBE = """
import json, sys
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")
from gi.repository import Adw, Gtk
Gtk.init()
Adw.init()
from minx.gtk import widgets
from minx.gtk.settings import SettingsPanel
panel = SettingsPanel(print, print, print, print)
panel.configure(json.loads(sys.argv[1]))
panel.sync(json.loads(sys.argv[2]))
widgets.plain_row(Adw.ActionRow(), "a & <b>", "c < d & e")
print("built")
"""


def test_rows_show_markup_characters_as_text():
    state = {
        **STATE,
        "model": "odd&<model>",
        "memory_dir": "/home/u/a&b <c>",
        "mcp_servers": [{"label": "docs & <more>", "url": "https://d/?a=1&b=2", "require_approval": "always",
                         "authorized": False}],
        "user_tools": ["tool&<x>"],
        "vector_store_ids": ["vs_<1>&2"],
        "log_path": "/logs/a&b.jsonl",
    }
    result = subprocess.run(
        [sys.executable, "-c", MARKUP_PROBE, json.dumps(HELLO), json.dumps(state)],
        capture_output=True, text=True, check=False,
    )
    assert result.stdout.splitlines()[-1] == "built", result.stderr
    assert "Failed to set text" not in result.stderr


class FakeWindow(Gtk.Window):
    """What the dialogs ask of the main window: its state, lookups and commands, recorded."""

    idle = GObject.Property(type=bool, default=True)

    def __init__(self, state: dict | None = None) -> None:
        super().__init__()
        self.state = state or {}
        self.hello = HELLO
        self.queries: list[tuple] = []
        self.commands: list[tuple] = []

    def query(self, name, arg, callback) -> None:
        self.queries.append((name, arg, callback))

    def run_command(self, line, origin="quiet", on_done=None) -> bool:
        self.commands.append((line, on_done))
        return True

    def open_file(self, path) -> None:
        self.commands.append((f"open {path}", None))

    def toast(self, text) -> None:
        self.commands.append((f"toast {text}", None))


RUNNING_JOB = {"id": 1, "status": "running, 3s", "running": True, "commands": ["sleep 60"], "log": "/logs/job-1.log"}


@pytest.mark.parametrize(
    ("make", "use"),
    [
        (dialogs.MemoryDialog, lambda dialog: dialog._listed(True, ["id:a  [2026-09-30 09:00 · core] likes tea"])),
        (dialogs.JobsDialog, lambda dialog: dialog._jobs.get_row_at_index(0).emit("activated")),
        (dialogs.SystemPromptDialog, lambda dialog: dialog._buffer.set_text("be brief")),
        (lambda parent: dialogs.DiagnosticsDialog(parent, ""), lambda dialog: dialog.feed("boom\n")),
    ],
    ids=["memory", "jobs", "system prompt", "stderr"],
)
def test_a_closed_dialog_is_freed_with_its_content(make, use):
    parent, host = FakeWindow({"jobs": [RUNNING_JOB]}), Adw.Window()
    host.present()
    dialog = make(parent)
    whole, content = dialog.weak_ref(), dialog.get_child().weak_ref()
    dialog.present(host)
    # libadwaita opens its sheet some frames later, and keeps what is on a sheet that was open
    run_until(lambda: content().get_mapped(), "the dialog did not come up in time")
    use(dialog)
    closing: list[bool] = []
    dialog.connect("closed", lambda shown: closing.append(shown.get_child() is not None))
    dialog.close()
    run_until(lambda: whole().get_root() is None, "the dialog did not leave the window in time")
    assert closing == [True]  # the closing animation still showed the content
    parent.queries.clear()  # an answer still on its way may keep it
    del dialog
    gc.collect()
    assert [whole(), content()] == [None, None]
    host.destroy()


def test_a_dialog_held_only_by_its_window_still_answers_its_controls():
    # the window keeps no Python reference to the system prompt's dialog, whose Python object goes while GTK still shows it
    parent = FakeWindow({"instructions": "be brief"})
    dialog = dialogs.SystemPromptDialog(parent)
    buttons = {child.get_label(): child for child in descendants(dialog.header) if isinstance(child, Gtk.Button)}
    dialog.present(parent)
    found = dialog.weak_ref()
    del dialog
    gc.collect()
    buttons["Apply"].emit("clicked")
    assert [line for line, _done in parent.commands] == ["/system be brief"]
    buttons["Default"].emit("clicked")
    assert found()._buffer.text == HELLO["default_instructions"]
    found().force_close()


def test_the_memory_dialog_shows_only_the_newest_answer_and_a_save_asks_for_nothing_itself():
    parent = FakeWindow()
    dialog = dialogs.MemoryDialog(parent)
    dialog.refresh()  # a second lookup of each, asked before the first answered
    older, newer = (callback for name, _arg, callback in parent.queries if name == "memory_list")
    newer(True, ["id:b  [2026-09-30 10:00 · auto] newer"])
    older(True, ["id:a  [2026-09-30 09:00 · auto] older"])
    shown = [row.get_title() for row in descendants(dialog._entries) if isinstance(row, Adw.ActionRow)]
    assert shown == ["newer"]
    older, newer = (callback for name, _arg, callback in parent.queries if name == "memory_digest")
    newer(True, "- likes tea")
    older(True, None)
    assert dialog._digest.get_text() == "- likes tea"
    asked = len(parent.queries)
    dialog._fact.set_text("a fact")
    dialog._save()
    # the command's idle and the save's own status line refresh the dialog; a callback on top would ask again
    assert parent.commands == [("/memory add a fact", None)]
    assert len(parent.queries) == asked


def test_a_status_line_refreshes_the_digest_and_the_listing_but_repeats_no_search():
    # a save lands after its command's idle, announced by a status line alone; a search is a call at OpenAI
    parent = FakeWindow()
    dialog = dialogs.MemoryDialog(parent)
    parent.queries.clear()
    dialog.refresh_stored()
    assert [name for name, _arg, _callback in parent.queries] == ["memory_digest", "memory_list"]
    dialog._search.set_text("tea")
    dialog._searched(dialog._search)
    parent.queries.clear()
    dialog.refresh_stored()
    assert [name for name, _arg, _callback in parent.queries] == ["memory_digest"]
    dialog.refresh()
    assert [(name, arg) for name, arg, _callback in parent.queries[1:]] == [("memory_digest", None), ("memory_search", "tea")]


def test_a_status_line_reaches_the_open_dialogs_and_a_quiet_commands_own_does_not():
    refreshed: list[str] = []
    fake = types.SimpleNamespace(
        props=types.SimpleNamespace(ready=True), _closing=False, _origin=None, toast=lambda _text: None,
        chat=types.SimpleNamespace(out=lambda _kind, _text: None),
        _jobs=types.SimpleNamespace(refresh=lambda: refreshed.append("jobs")),
        _memory=types.SimpleNamespace(refresh_stored=lambda: refreshed.append("memory")),
    )
    window.MainWindow._ev_out(fake, {"ev": "out", "kind": "info", "text": "x"})
    assert refreshed == []
    window.MainWindow._ev_out(fake, {"ev": "out", "kind": "status", "text": "memory: saved to core digest"})
    assert refreshed == ["jobs", "memory"]
    fake._origin = "quiet"
    window.MainWindow._ev_out(fake, {"ev": "out", "kind": "status", "text": "saving to the core digest"})
    assert refreshed == ["jobs", "memory"]  # that command's idle follows and refreshes both


def test_a_failed_memory_lookup_is_shown_as_a_failure_not_as_empty_or_results():
    parent = FakeWindow()
    dialog = dialogs.MemoryDialog(parent)
    for _name, _arg, callback in parent.queries:
        callback(False, "minx is not running")
    shown = [row.get_title() for row in descendants(dialog._entries) if isinstance(row, Adw.ActionRow)]
    assert shown == ["error: minx is not running"]
    assert dialog._status.get_text() == ""
    assert dialog._digest.get_text() == "error: minx is not running"
    dialog._search.set_text("tea")
    dialog._searched(dialog._search)
    parent.queries[-1][2](False, "minx exited")
    shown = [row.get_title() for row in descendants(dialog._entries) if isinstance(row, Adw.ActionRow)]
    assert shown == ["error: minx exited"]
    assert dialog._status.get_text() == ""


def test_the_jobs_dialog_reloads_a_log_once_its_job_ends_and_stops_a_running_job():
    parent = FakeWindow({"jobs": [RUNNING_JOB]})
    dialog = dialogs.JobsDialog(parent)
    dialog._open(RUNNING_JOB)

    def log_reads() -> int:
        return sum(1 for name, _arg, _callback in parent.queries if name == "job_log")

    assert log_reads() == 1
    dialog.refresh([RUNNING_JOB])
    dialog.refresh()
    assert log_reads() == 1  # every status line refreshes the listing; a running job's log waits for Reload
    assert dialog._stop.get_visible()
    dialog._stop.emit("clicked")
    assert parent.commands == [("/jobs stop 1", None)]
    dialog.refresh([{**RUNNING_JOB, "status": "exit 143, 4s", "running": False}])
    assert log_reads() == 2
    assert not dialog._stop.get_visible()
    dialog._popped()
    dialog.refresh([RUNNING_JOB])
    assert log_reads() == 2


def test_the_jobs_dialog_keeps_its_listing_and_the_newest_log_when_lookups_misbehave():
    parent = FakeWindow({"jobs": [RUNNING_JOB]})
    dialog = dialogs.JobsDialog(parent)
    parent.queries[-1][2](False, "minx exited")  # the jobs are detached and may still run
    assert dialog._listing.get_visible() and not dialog._empty.get_visible()
    dialog._open(RUNNING_JOB)
    view = dialog._log[1]
    dialog._load(1, view)  # Reload, asked before the first log answered
    older, newer = (callback for name, _arg, callback in parent.queries if name == "job_log")
    newer(True, "whole log\n")
    older(True, "part")
    assert view.text == "whole log\n"


def test_the_jobs_dialog_shows_only_the_newest_listing():
    # the bridge answers each lookup on its own thread, so an older listing can arrive after a newer one or after an idle's snapshot
    ended = {**RUNNING_JOB, "status": "exit 0, 4s", "running": False}
    parent = FakeWindow({"jobs": [RUNNING_JOB]})
    dialog = dialogs.JobsDialog(parent)
    dialog.refresh()  # a second lookup, asked before the first answered
    older, newer = (callback for name, _arg, callback in parent.queries if name == "jobs")
    newer(True, [ended])
    older(True, [RUNNING_JOB])
    assert dialog._running == {1: False}
    dialog.refresh()
    dialog.refresh([ended])  # an idle's snapshot, while that lookup is still on its way
    parent.queries[-1][2](True, [RUNNING_JOB])
    assert dialog._running == {1: False}


def test_the_stderr_dialog_drops_its_placeholder_for_the_first_output():
    dialog = dialogs.DiagnosticsDialog(FakeWindow(), "")
    assert dialog._view.text == "(nothing yet)"
    dialog.feed("Traceback\n")
    dialog.feed("boom\n")
    assert dialog._view.text == "Traceback\nboom\n"
    kept = dialogs.DiagnosticsDialog(FakeWindow(), "earlier\n")
    kept.feed("later\n")
    assert kept._view.text == "earlier\nlater\n"


def test_events_without_a_kind_read_as_the_default_kinds():
    seen: list[tuple] = []
    fake = types.SimpleNamespace(
        props=types.SimpleNamespace(ready=True), _closing=False, _origin=None, _jobs=None, _startup=[],
        chat=types.SimpleNamespace(
            out=lambda kind, text: seen.append(("out", kind, text)),
            dim=lambda kind, text: seen.append(("dim", kind, text)),
        ),
    )
    window.MainWindow._ev_out(fake, {"ev": "out", "text": "x"})
    window.MainWindow._ev_dim(fake, {"ev": "dim", "text": "y"})
    assert seen == [("out", "info", "x"), ("dim", "dim", "y")]


@pytest.mark.parametrize(
    ("argv", "kept"),
    [
        (["--prompt", "hi", "--effort", "low"], ["--effort", "low"]),
        (["--effort", "low", "--prompt=hi there"], ["--effort", "low"]),
        (["--prompt", "-5 apples", "--stats"], ["--stats"]),
        (["--system=--prompt", "--stats"], ["--system=--prompt", "--stats"]),
        ([], []),
    ],
)
def test_a_restart_leaves_out_the_prompt(argv, kept):
    assert window._without_prompt(argv) == kept


def test_the_prompt_leaves_the_restart_switches_once_it_is_sent():
    shown: list[str] = []
    fake = types.SimpleNamespace(
        _argv=["--prompt", "hi", "--stats"], _origins={}, _origin=None,
        chat=types.SimpleNamespace(user=shown.append), props=types.SimpleNamespace(busy=False),
    )
    window.MainWindow._ev_busy(fake, {"ev": "busy", "id": None, "text": "hi"})
    assert shown == ["hi"]
    assert fake._argv == ["--stats"]


def test_the_window_takes_a_message_only_when_minx_can_run_it():
    sent: list[tuple] = []
    fake = types.SimpleNamespace(
        _can_run=lambda: False, state={"attachments": []},
        chat=types.SimpleNamespace(user=lambda *_args: None), scroller=types.SimpleNamespace(scroll_to_end=lambda: None),
        _submit=lambda line, origin, history, on_done: sent.append((line, origin, history)),
    )
    assert window.MainWindow._send(fake, None, " hi ") is False
    fake._can_run = lambda: True
    assert window.MainWindow._send(fake, None, " hi ") is True
    assert sent == [("hi", "chat", True)]


def test_abandon_turns_into_force_quit():
    sent: list[str] = []
    fake = types.SimpleNamespace(
        backend=types.SimpleNamespace(interrupt=lambda: sent.append("SIGINT"), kill=lambda: sent.append("SIGKILL")),
        _abandoned=False, _abandon_label=Gtk.Label(label="Abandon Memory Writes"),
    )
    window.MainWindow._abandon(fake)
    assert sent == ["SIGINT"]
    assert fake._abandon_label.get_label() == "Force Quit"
    window.MainWindow._abandon(fake)
    assert sent == ["SIGINT", "SIGKILL"]


def test_an_unexpected_exit_ends_the_shell_card():
    ended: list[bool] = []
    backend = object()
    fake = types.SimpleNamespace(
        backend=backend, props=types.SimpleNamespace(ready=True, busy=True), _origins={}, _done={}, _queries={},
        _origin=None, _closing=False,
        chat=types.SimpleNamespace(split=lambda: None, retract_gates=lambda: None, end_shell=lambda: ended.append(True)),
        _banner=types.SimpleNamespace(set_title=lambda _title: None, set_revealed=lambda _shown: None),
    )
    window.MainWindow._exited(fake, backend, 1)
    assert ended == [True]


@pytest.mark.parametrize(
    ("startup", "stderr", "page"),
    [
        (["the API refused the key (401)"], [], "the API refused the key (401)\nexit code 1"),
        ([], [], "exit code 1"),
        (["starting"], ["\nTraceback\n  boom\n"], "starting\nTraceback\n  boom\nexit code 1"),
    ],
)
def test_the_failure_page_joins_only_what_there_is(startup, stderr, page):
    failed: list[str] = []
    backend = object()
    fake = types.SimpleNamespace(
        backend=backend, props=types.SimpleNamespace(ready=False, busy=True), _origins={}, _done={}, _queries={},
        _origin=None, _closing=False, _startup=startup, _stderr=stderr, _session_stderr=0, _fail=failed.append,
        chat=types.SimpleNamespace(split=lambda: None, retract_gates=lambda: None, end_shell=lambda: None),
    )
    window.MainWindow._exited(fake, backend, 1)
    assert failed == [page]


@pytest.mark.parametrize("backend", [None, types.SimpleNamespace(running=False)], ids=["no backend", "a dead backend"])
def test_a_quit_confirmed_after_minx_died_closes_the_window_at_once(backend):
    destroyed: list[bool] = []
    fake = types.SimpleNamespace(backend=backend, _closing=False, destroy=lambda: destroyed.append(True))
    window.MainWindow._shut_down(fake)
    assert destroyed == [True]
    assert fake._closing is False  # no exit is coming, so nothing may wait for one


def test_a_quit_while_minx_runs_waits_for_its_exit():
    calls: list[str] = []
    fake = types.SimpleNamespace(
        backend=types.SimpleNamespace(running=True, close=lambda: calls.append("close")), _closing=False,
        destroy=lambda: calls.append("destroy"), _sync_sensitivity=lambda: calls.append("sync"),
        _closing_page=types.SimpleNamespace(set_description=calls.append),
        _stack=types.SimpleNamespace(set_visible_child_name=calls.append),
    )
    window.MainWindow._shut_down(fake)
    assert fake._closing is True
    assert calls == ["sync", "Waiting for minx to finish", "closing", "close"]


def idle_window(closing: bool) -> tuple[types.SimpleNamespace, list[str]]:
    """A window fake with every attribute _ev_idle touches, and the page moves it makes in order."""
    moves: list[str] = []
    fake = types.SimpleNamespace(
        props=types.SimpleNamespace(busy=True, ready=False), state={}, _origin="chat", _closing=closing, _memory=None,
        _jobs=None, _done={}, set_focus=lambda _widget: moves.append("unfocus"), _update_title=lambda: None,
        chat=types.SimpleNamespace(split=lambda: None, retract_gates=lambda: None),
        _stack=types.SimpleNamespace(set_visible_child_name=moves.append),
        composer=types.SimpleNamespace(focus=lambda: moves.append("focus"), set_attachments=lambda _paths: None),
        settings=types.SimpleNamespace(sync=lambda _state: None),
    )
    return fake, moves


def test_the_first_idle_shows_the_chat_page():
    fake, moves = idle_window(closing=False)
    window.MainWindow._ev_idle(fake, {"ev": "idle", "id": None, "state": {}})
    assert fake.props.ready is True
    assert fake.props.busy is False
    assert moves == ["unfocus", "chat", "focus"]


def test_an_idle_during_a_close_keeps_the_closing_page():
    fake, moves = idle_window(closing=True)
    window.MainWindow._ev_idle(fake, {"ev": "idle", "id": None, "state": {}})
    assert fake.props.ready is True
    assert fake.props.busy is False
    assert moves == []


def test_the_app_icons_ship_in_the_package():
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    from minx.gtk import app

    theme = Gtk.IconTheme(search_path=[str(app.ICONS)])  # the package alone, not an installed copy
    for name in (APP_ID, f"{APP_ID}-symbolic"):
        icon = theme.lookup_icon(name, None, 16, 1, Gtk.TextDirection.NONE, 0)
        path = Path(icon.get_file().get_path())
        assert path.is_relative_to(app.ICONS)
        assert path.name == f"{name}.svg"
        assert GdkPixbuf.Pixbuf.new_from_file(str(path)).get_width() > 0


def test_the_shortcuts_dialog_lists_every_key_the_app_binds():
    # the two tables are kept by hand, and a key rebound in one alone would leave the dialog naming a key that does nothing
    from minx.gtk import app

    listed = {accelerator for _title, accelerator in dialogs.SHORTCUTS}
    assert {keys[0] for keys in app._ACCELERATORS.values()} <= listed


def test_the_about_dialog_names_the_app_and_its_minx():
    about = dialogs.about({"minx_version": "0.4.1"})
    assert about.get_application_name() == APP_NAME
    assert about.get_application_icon() == APP_ID
    assert "minx 0.4.1" in about.get_comments()
