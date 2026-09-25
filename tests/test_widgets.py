"""Widgets on a real display: streamed markdown, chat routing, gates, composer, settings."""

from __future__ import annotations

import json
import subprocess
import sys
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

from minx.gtk import (  # noqa: E402
    APP_ID,
    APP_NAME,
    chat,
    dialogs,
    markdown,
    markup,
    widgets,
)
from minx.gtk.composer import Composer  # noqa: E402
from minx.gtk.settings import SettingsPanel  # noqa: E402
from minx.gtk.widgets import CodeView, Remeasure, TermView  # noqa: E402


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
    view.out("status", "s1")
    view.out("status", "s2")
    view.delta("b")
    view.out("warn", "w")
    view.out("warn", "w2")
    rows = children(view)
    assert [type(row).__name__ for row in rows] == ["MarkdownView", "LineRow", "MarkdownView", "LineRow", "LineRow"]
    assert rows[1]._label.get_text() == "s1\ns2"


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


def test_composer_sends_and_walks_history():
    composer = Composer()
    sent: list[str] = []
    composer.connect("send", lambda _composer, text: sent.append(text))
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


def test_an_input_method_keeps_enter_and_arrows_while_composing():
    composer = Composer()
    sent: list[str] = []
    composer.connect("send", lambda _composer, text: sent.append(text))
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
    composer.connect("send", lambda _composer, text: events.append(text))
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


HELLO = {
    "minx_version": "0.4.1",
    "default_model": "gpt-5.6-luna",
    "default_instructions": "terse",
    "models": ["gpt-5.6-luna", "gpt-5.6-sol"],
    "model_data_verified": "2026-08-30",
    "vocab": {
        "effort": ["none", "low", "high"],
        "verbosity": ["low", "high"],
        "summary": ["auto", "concise"],
        "reasoning_context": ["auto", "all_turns"],
        "service_tier": ["auto", "flex"],
        "cache_retention": ["in_memory", "24h"],
        "tool_choice": ["auto", "none"],
        "web_context": ["low", "high"],
        "tool_keys": ["functions", "shell", "file_search", "mcp"],
        "image_size": ["auto", "1024x1024"],
        "image_quality": ["auto", "high"],
        "image_format": ["png", "webp"],
        "image_background": ["auto", "opaque"],
        "image_fidelity": ["low", "high"],
    },
}

STATE = {
    "model": "gpt-9-custom",
    "effort": "high",
    "verbosity": None,
    "show_reasoning": False,
    "summary": "auto",
    "reasoning_context": None,
    "temperature": 0.5,
    "top_p": None,
    "max_output_tokens": 1000,
    "service_tier": None,
    "cache_retention": "24h",
    "tool_choice": "auto",
    "parallel_tool_calls": False,
    "web_context_size": None,
    "stall_notice_seconds": 5.0,
    "auto_compact_threshold": 0.8,
    "web_allowed_domains": ["a.org"],
    "web_blocked_domains": [],
    "enabled_tools": ["functions", "shell"],
    "usertools": True,
    "user_tools": ["weather"],
    "image": {"model": None, "size": "auto", "quality": "high", "output_format": "png",
              "background": "auto", "input_fidelity": None},
    "mcp_servers": [{"label": "docs", "url": "https://d", "require_approval": "never", "authorized": True}],
    "vector_store_ids": [],
    "out_dir": "/home/u/.minx/output/20260916",
    "stats": False,
    "log_json": True,
    "log_path": "/home/u/.minx/output/20260916/minx-1.jsonl",
    "auto": False,
    "yes": True,
    "memory_dir": "/home/u/.minx",
    "memory_user": "u",
    "cache_key": "minx-abc",
    "ci_memory_limit": None,
    "history_items": 4,
    "context_tokens": 1234,
    "context_window": None,
    "usage": {"summary": "1 API calls"},
}


def settings_rows(panel: SettingsPanel) -> dict[str, Gtk.Widget]:
    return {
        row.get_title(): row
        for row in descendants(panel)
        if isinstance(row, Adw.PreferencesRow) and row.get_title()
    }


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

    rows["Effort"].set_selected(2)
    rows["Parallel Tool Calls"].set_selected(0)
    rows["shell"].set_active(False)
    rows["Temperature"].set_text("")
    rows["Temperature"].emit("apply")
    rows["Other Model ID"].set_text("")
    rows["Other Model ID"].emit("apply")
    rows["Input Fidelity"].set_selected(2)
    rows["Upload a File"].emit("activated")
    rows["Answer Every Gate"].set_active(True)
    assert ran == [
        "/effort low",
        "/set parallel off",
        "/tool shell off",
        "/set temperature off",
        "/image fidelity high",
        "/ui-files-add /docs/a b.pdf",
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
    code.set_text("new")  # a replaced text changes the buffer twice: delete, then insert
    assert [made.requests for made in FakeRemeasure.made] == [3, 5]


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


def test_memory_listing_lines_parse():
    assert dialogs.parse_entry("id:abc-1  [2026-09-16 10:00 · core] likes tea") == (
        "abc-1", "2026-09-16 10:00 · core", "likes tea",
    )
    assert dialogs.parse_entry("id:x  [undated] plain") == ("x", "undated", "plain")
    assert dialogs.parse_entry("id:x  no brackets") == ("x", "", "no brackets")
    assert dialogs.parse_entry("error: memory list failed: boom") is None
    assert dialogs.split_meta("[2026-09-16 10:00 · auto] a ] b") == ("2026-09-16 10:00 · auto", "a ] b")
    assert dialogs.split_meta("no matching memories") == ("", "no matching memories")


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


def test_the_about_dialog_names_the_app_and_its_minx():
    about = dialogs.about({"minx_version": "0.4.1"})
    assert about.get_application_name() == APP_NAME
    assert about.get_application_icon() == APP_ID
    assert "minx 0.4.1" in about.get_comments()
