"""The conversation: one row per thing minx shows, streamed rows growing in place."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Protocol

from gi.repository import Adw, GLib, Gtk, Pango

from minx.gtk import layout, markup
from minx.gtk.markdown import MarkdownView
from minx.gtk.widgets import CodeView, TermView, icon_button, text_label

_LINE_CLASSES = {
    "status": ("caption", "dim-label"),
    "info": ("monospace", "dim-label"),
    "plain": (),
    "line": ("caption", "dim-label", "monospace"),
    "raw": ("monospace", "dim-label"),
}
_LINE_ICONS = {"warn": "dialog-warning-symbolic", "error": "dialog-error-symbolic"}
# consecutive lines of these kinds read as one block, the way the terminal prints them
_MERGED = ("status", "info", "line", "raw")

_CHOICE_LABELS = {"yes": "Approve", "background": "Run in Background", "no": "Decline"}
_OUTCOMES = {
    "yes": ("object-select-symbolic", "Approved"),
    "background": ("object-select-symbolic", "Sent to the background"),
    "no": ("action-unavailable-symbolic", "Declined"),
    "interrupted": ("action-unavailable-symbolic", "Interrupted"),
}


class _Sink(Protocol):
    """A row a stream grows: fed text as it arrives, finished when the stream ends."""

    def feed(self, text: str, /) -> None: ...

    def finish(self) -> None: ...


def outcome_text(outcome: dict, interrupted: bool) -> str:
    """How a finished shell command ended, in the words minx's shell contract uses."""
    kind = outcome.get("type")
    if kind == "exit":
        code = outcome.get("exit_code")
        return f"interrupted (exit {code})" if interrupted else f"exit {code}"
    if kind == "timeout":
        return "timed out"
    return "did not run"


class LineRow(Gtk.Box):
    """One line minx printed, or a run of same-kind lines."""

    def __init__(self, kind: str, text: str) -> None:
        super().__init__(spacing=6)
        self.kind = kind
        self._lines = [text]
        icon = _LINE_ICONS.get(kind)
        if icon:
            self.add_css_class(f"line-{kind}")
            self.append(Gtk.Image(icon_name=icon, valign=Gtk.Align.START))
        self._label = text_label(text, *_LINE_CLASSES.get(kind, ()))
        self._label.set_hexpand(True)
        self.append(self._label)

    def add_line(self, text: str) -> None:
        self._lines.append(text)
        self._label.set_text("\n".join(self._lines))


class UserRow(Gtk.Box):
    """What the user sent: a message with its attachments, or a command."""

    def __init__(self, text: str, attachments: list[str], command: bool) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.END)
        self.add_css_class("command-bubble" if command else "user-bubble")
        self.append(text_label(text, *(("monospace",) if command else ())))
        for path in attachments:
            chip = Gtk.Box(spacing=6)
            chip.add_css_class("caption")
            chip.append(Gtk.Image(icon_name="mail-attachment-symbolic"))
            chip.append(Gtk.Label(label=os.path.basename(path), ellipsize=Pango.EllipsizeMode.MIDDLE, tooltip_text=path))
            self.append(chip)


class ReasoningRow(Gtk.Expander):
    """Reasoning summaries, dim and collapsible."""

    def __init__(self) -> None:
        super().__init__(label="Reasoning", expanded=True)
        self.view = MarkdownView()
        self.view.add_css_class("dim-label")
        self.set_child(self.view)


class ApprovalBar(Adw.Bin):
    """A gate: the question minx asks and one button per answer, wrapping onto more lines when narrow."""

    def __init__(self, prompt: str, choices: list[str], on_pick: Callable[[str], None]) -> None:
        super().__init__()
        self.add_css_class("approval")
        self._on_pick = on_pick
        # spread puts the answers at the end of the question's line; on a line of their own they start it
        self._line = Adw.WrapBox(child_spacing=6, line_spacing=6, justify=Adw.JustifyMode.SPREAD,
                                 justify_last_line=True)
        self._line.append(text_label(prompt, "heading"))
        self._buttons = Adw.WrapBox(child_spacing=6, line_spacing=6, valign=Gtk.Align.CENTER)
        for choice in choices:
            label = "Run" if choice == "yes" and "background" in choices else _CHOICE_LABELS.get(choice, choice)
            button = Gtk.Button(label=label)
            if choice == "yes":
                button.add_css_class("suggested-action")
            button.connect("clicked", self._picked, choice)
            self._buttons.append(button)
        self._line.append(self._buttons)
        self.set_child(self._line)

    def _picked(self, _button: Gtk.Button, choice: str) -> None:
        self._buttons.set_sensitive(False)  # one answer per gate; the bridge confirms it
        self._on_pick(choice)

    def resolve(self, value: str) -> None:
        icon, text = _OUTCOMES.get(value, ("action-unavailable-symbolic", value))
        self._line.remove(self._buttons)
        result = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        result.add_css_class("dim-label")
        result.append(Gtk.Image(icon_name=icon))
        result.append(Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0))
        self._line.append(result)


class BlockRow(Gtk.Box):
    """Content minx shows for review, with the gate that asks about it."""

    def __init__(self, title: str, body: str) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.append(CodeView(body.removesuffix("\n"), markup.block_language(title), title))
        self.gated = False

    def attach(self, bar: ApprovalBar) -> None:
        self.gated = True
        self.append(bar)


class ShellRow(Gtk.Box):
    """One approved shell command and its live output."""

    def __init__(self, command: str) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("card")
        self.add_css_class("shell-card")
        header = Gtk.Box(spacing=6)
        header.add_css_class("code-header")
        self._spinner = Adw.Spinner()
        header.append(self._spinner)
        command_label = text_label(f"$ {command}", "monospace")
        command_label.set_hexpand(True)
        header.append(command_label)
        self._outcome = Gtk.Label(valign=Gtk.Align.CENTER)
        self._outcome.add_css_class("caption")
        self._outcome.add_css_class("dim-label")
        header.append(self._outcome)
        self.append(header)
        self._output = TermView()
        self._output.set_visible(False)
        self.append(self._output)

    def feed(self, text: str) -> None:
        self._output.set_visible(True)
        self._output.feed(text)

    def finish(self, outcome: dict, interrupted: bool) -> None:
        self.end(outcome_text(outcome, interrupted))

    def end(self, text: str) -> None:
        """Stops the spinner beside the last word on how the command ended."""
        self._output.finish()
        self._output.set_visible(bool(self._output.text))
        self._spinner.set_visible(False)
        self._outcome.set_text(text)


class CitationsRow(Gtk.Box):
    """The web sources and files a reply cited."""

    def __init__(self, urls: list[dict], files: list[str]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        if urls:
            self.append(text_label("Sources", "caption-heading", "dim-label"))
        for number, source in enumerate(urls, 1):
            url, title = str(source.get("url", "")), str(source.get("title", ""))
            href = markup.safe_href(url)
            text = markup.escape(title or url)
            if href:
                text = f'<a href="{markup.escape(href)}">{text}</a>'
            label = text_label(f"{number}. {text}", "caption", markup=True)
            label.set_tooltip_text(url)
            self.append(label)
        if files:
            self.append(text_label("Files cited: " + ", ".join(files), "caption", "dim-label"))


class ImageRow(Gtk.Box):
    """A generated image, shown and openable."""

    def __init__(self, path: str, on_open: Callable[[str], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        picture = Gtk.Picture.new_for_filename(path)
        picture.set_can_shrink(True)
        picture.set_content_fit(Gtk.ContentFit.SCALE_DOWN)
        picture.set_halign(Gtk.Align.START)
        picture.set_alternative_text(path)
        picture.add_css_class("card")
        self.append(picture)
        footer = Gtk.Box(spacing=6)
        name = text_label(path, "caption", "dim-label")
        name.set_hexpand(True)
        footer.append(name)
        footer.append(icon_button("document-open-symbolic", "Open", lambda: on_open(path)))
        self.append(footer)


class NoticeRow(Gtk.Box):
    """Output minx wrote to stderr, counted, with a way to read it."""

    def __init__(self, on_show: Callable[[], None]) -> None:
        super().__init__(spacing=6)
        self._count = 0
        self._label = text_label("", "caption", "dim-label")
        self._label.set_hexpand(True)
        self.append(Gtk.Image(icon_name="utilities-terminal-symbolic"))
        self.append(self._label)
        button = Gtk.Button(label="Show", valign=Gtk.Align.CENTER)
        button.add_css_class("flat")
        button.connect("clicked", lambda _button: on_show())
        self.append(button)
        self.bump()

    def bump(self) -> None:
        self._count += 1
        self._label.set_text(f"minx wrote to stderr ({self._count} chunk{'s' if self._count > 1 else ''})")


class DividerRow(Gtk.Box):
    """A caption between two rules, marking a break in the conversation such as a restart."""

    def __init__(self, text: str) -> None:
        super().__init__(spacing=12)
        self.add_css_class("dim-label")
        self.append(Gtk.Separator(hexpand=True, valign=Gtk.Align.CENTER))
        self.append(Gtk.Label(label=text, css_classes=["caption"], wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                              justify=Gtk.Justification.CENTER))
        self.append(Gtk.Separator(hexpand=True, valign=Gtk.Align.CENTER))


class ChatView(Gtk.Box):
    """Routes minx's events into rows; tracks which row a stream is still growing."""

    def __init__(
        self,
        on_answer: Callable[[int, str], None],
        on_open: Callable[[str], None],
        on_show_stderr: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add_css_class("chat")
        self._on_answer = on_answer
        self._on_open = on_open
        self._on_show_stderr = on_show_stderr
        self._stream: tuple[str, _Sink] | None = None
        self._shell: ShellRow | None = None
        self._last: Gtk.Widget | None = None
        self._gates: dict[int, ApprovalBar] = {}

    def _add(self, row: Gtk.Widget) -> None:
        self.append(row)
        self._last = row

    def split(self) -> None:
        """Ends the row a stream was growing; the next text starts a new one."""
        if self._stream is not None:
            self._stream[1].finish()
            self._stream = None

    def user(self, text: str, attachments: list[str] | None = None, command: bool = False) -> None:
        self.split()
        self._add(UserRow(text, attachments or [], command))

    def out(self, kind: str, text: str) -> None:
        # minx breaks the line before a line of its own, so one arriving mid-stream came from another thread: the stream keeps growing
        if kind in _MERGED and isinstance(self._last, LineRow) and self._last.kind == kind:
            self._last.add_line(text)
            return
        self._add(LineRow(kind, text))

    def reply(self) -> None:
        self.split()
        view = MarkdownView()
        self._add(view)
        self._stream = ("reply", view)

    def delta(self, text: str) -> None:
        if self._stream is None or self._stream[0] != "reply":
            self.reply()
        assert self._stream is not None
        self._stream[1].feed(text)

    def dim(self, kind: str, text: str) -> None:
        if kind == "shell" and self._shell is not None:
            self._shell.feed(text)
            return
        if self._stream is None or self._stream[0] != kind:
            self.split()
            row: Gtk.Widget
            sink: _Sink
            if kind == "reasoning":
                reasoning = ReasoningRow()
                row, sink = reasoning, reasoning.view
            elif kind == "code":
                code = CodeView("", "python3", "code interpreter")
                row, sink = code, code
            else:
                term = TermView()
                row, sink = term, term
            self._add(row)
            self._stream = (kind, sink)
        self._stream[1].feed(text)

    def block(self, title: str, body: str) -> None:
        self.split()
        self._add(BlockRow(title, body))

    def confirm(self, gate_id: int, prompt: str, choices: list[str]) -> None:
        self.split()
        bar = ApprovalBar(prompt, choices, lambda value: self._on_answer(gate_id, value))
        self._gates[gate_id] = bar
        last = self._last
        if isinstance(last, BlockRow) and not last.gated:
            last.attach(bar)
        else:
            self._add(bar)

    def confirm_end(self, gate_id: int, value: str) -> None:
        bar = self._gates.pop(gate_id, None)
        if bar is not None:
            bar.resolve(value)

    def retract_gates(self) -> None:
        """Gates still open when minx went idle were abandoned with their turn."""
        for bar in self._gates.values():
            bar.resolve("interrupted")
        self._gates.clear()

    def citations(self, urls: list[dict], files: list[str]) -> None:
        self.split()
        self._add(CitationsRow(urls, files))

    def image(self, path: str) -> None:
        self.split()
        self._add(ImageRow(path, self._on_open))

    def shell_start(self, command: str) -> None:
        self.split()
        self._shell = ShellRow(command)
        self._add(self._shell)

    def shell_end(self, outcome: dict, interrupted: bool) -> None:
        if self._shell is not None:
            self._shell.finish(outcome, interrupted)
            self._shell = None

    def end_shell(self) -> None:
        """minx exited, so a command still shown running will never report its end."""
        if self._shell is not None:
            self._shell.end("minx exited")
            self._shell = None

    def stderr_notice(self) -> None:
        if isinstance(self._last, NoticeRow):
            self._last.bump()
            return
        self._add(NoticeRow(self._on_show_stderr))

    def divider(self, text: str) -> None:
        self.split()
        self._add(DividerRow(text))


class ChatScroller(Gtk.Overlay):
    """The chat in its reading column, following new rows while the view sits at the bottom."""

    def __init__(self, chat: ChatView) -> None:
        super().__init__(vexpand=True)
        self._scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        # natural, or rows that can shrink (images) collapse to their minimum
        self._scroll.set_child(Gtk.Viewport(
            vscroll_policy=Gtk.ScrollablePolicy.NATURAL,
            child=Adw.Clamp(maximum_size=layout.COLUMN_WIDTH, child=chat),
        ))
        self.set_child(self._scroll)
        self._sticky = True
        self._settling = False
        self._following = False
        adjustment = self._scroll.get_vadjustment()
        adjustment.connect("value-changed", self._moved)
        adjustment.connect("notify::upper", self._grew)
        adjustment.connect("notify::page-size", self._grew)
        self._jump = icon_button(
            "go-bottom-symbolic", "Scroll to the end", self.scroll_to_end, "osd", "circular"
        )
        self._jump.set_halign(Gtk.Align.END)
        self._jump.set_valign(Gtk.Align.END)
        self._jump.add_css_class("jump-button")
        self._jump.set_visible(False)
        self.add_overlay(self._jump)

    def _at_end(self) -> bool:
        adjustment = self._scroll.get_vadjustment()
        return round(adjustment.get_value() + adjustment.get_page_size()) >= round(adjustment.get_upper())

    def _moved(self, _adjustment: Gtk.Adjustment) -> None:
        if self._settling:
            return
        self._sticky = self._at_end()
        self._jump.set_visible(not self._sticky)

    def _grew(self, *_args) -> None:
        if self._sticky and not self._following:
            self._following = True
            GLib.idle_add(self._follow)  # the viewport ignores a new value set during its own allocation

    def _follow(self) -> bool:
        self._following = False
        if self._sticky:
            self.scroll_to_end()
        return GLib.SOURCE_REMOVE

    def scroll_to_end(self) -> None:
        adjustment = self._scroll.get_vadjustment()
        self._settling = True
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
        self._settling = False
        self._sticky = True
        self._jump.set_visible(False)
