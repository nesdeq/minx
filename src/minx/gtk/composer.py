"""The message box: Enter sends, Shift+Enter breaks the line, Up and Down walk past input."""

from __future__ import annotations

import os
from typing import ClassVar

from gi.repository import Adw, Gdk, GLib, GObject, Gtk, Pango

from minx.gtk import layout
from minx.gtk.widgets import Remeasure, icon_button


class Composer(Gtk.Box):
    """Emits send(text), answered with whether the window took it, stop, attach and detach(index); the window decides what they do."""

    __gsignals__: ClassVar[dict[str, tuple]] = {
        "send": (GObject.SignalFlags.RUN_LAST, bool, (str,)),
        "stop": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "attach": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "detach": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
    }

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("composer")
        self._busy = False
        self._composing = False
        self._history: list[str] = []
        self._cursor: int | None = None
        self._chips = Adw.WrapBox(child_spacing=6, line_spacing=6, visible=False)
        self.append(self._chips)

        row = Gtk.Box(spacing=6)
        row.append(
            icon_button("mail-attachment-symbolic", "Attach a file for the next message (Ctrl+O)",
                        lambda: self.emit("attach"), "flat", "circular")
        )
        self._view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
        self._view.add_css_class("composer-input")
        self._buffer = self._view.get_buffer()
        self._remeasure = Remeasure(self._view)
        self._buffer.connect("changed", self._changed)
        self._view.connect("preedit-changed", self._preedit_changed)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self._view.add_controller(keys)
        # no vertical scrollbar until the text outgrows the cap: its minimum height would set the box's
        self._scroller = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.NEVER,
            propagate_natural_height=True,
            max_content_height=layout.COMPOSER_HEIGHT,
            hexpand=True,
            child=self._view,
        )
        self._scroller.add_css_class("card")
        self._fitting = False
        self._scroller.get_vadjustment().connect("notify::upper", self._fit)
        overlay = Gtk.Overlay(child=self._scroller, hexpand=True)
        self._placeholder = Gtk.Label(
            label="Message minx, or type /help",
            xalign=0,
            can_target=False,
            valign=Gtk.Align.START,
            ellipsize=Pango.EllipsizeMode.END,
        )
        self._placeholder.add_css_class("dim-label")
        self._placeholder.add_css_class("composer-placeholder")
        overlay.add_overlay(self._placeholder)
        row.append(overlay)
        self._action = Gtk.Button(valign=Gtk.Align.CENTER)
        self._action.add_css_class("circular")
        self._action.connect("clicked", self._act)
        row.append(self._action)
        self.append(row)
        self.set_busy(False)

    @property
    def text(self) -> str:
        return self._buffer.get_text(self._buffer.get_start_iter(), self._buffer.get_end_iter(), False)

    def focus(self) -> None:
        self._view.grab_focus()

    def set_busy(self, busy: bool) -> None:
        """While minx works, the send button stops it instead."""
        self._busy = busy
        for css in ("suggested-action", "destructive-action"):
            self._action.remove_css_class(css)
        if busy:
            self._action.set_icon_name("media-playback-stop-symbolic")
            self._action.set_tooltip_text("Stop (Esc)")
            self._action.add_css_class("destructive-action")
        else:
            self._action.set_icon_name("go-up-symbolic")
            self._action.set_tooltip_text("Send (Enter)")
            self._action.add_css_class("suggested-action")

    def set_history(self, items: list[str]) -> None:
        self._history = list(items)
        self._cursor = None

    def set_attachments(self, paths: list[str]) -> None:
        self._chips.remove_all()
        for index, path in enumerate(paths):
            chip = Gtk.Box(spacing=3)
            chip.add_css_class("attachment-chip")
            chip.append(Gtk.Image(icon_name="mail-attachment-symbolic"))
            chip.append(Gtk.Label(label=os.path.basename(path), tooltip_text=path,
                                  ellipsize=Pango.EllipsizeMode.MIDDLE))
            chip.append(icon_button("window-close-symbolic", "Remove",
                                    lambda index=index: self.emit("detach", index), "flat", "circular"))
            self._chips.append(chip)
        self._chips.set_visible(bool(paths))

    def _act(self, _button: Gtk.Button) -> None:
        if self._busy:
            self.emit("stop")
        else:
            self._submit()

    def _submit(self) -> None:
        text = self.text
        if self._busy or not text.strip():
            return
        if not self.emit("send", text):
            return  # refused, so the text stays to send once the window can take it
        if not self._history or self._history[-1] != text.strip():
            self._history.append(text.strip())
        self._buffer.set_text("")

    def _changed(self, _buffer: Gtk.TextBuffer) -> None:
        self._cursor = None  # an entry once edited is a draft, which no walk may overwrite
        self._placeholder.set_visible(self._buffer.get_char_count() == 0)
        self._remeasure.request()

    def _fit(self, *_args) -> None:
        if not self._fitting:
            self._fitting = True
            GLib.idle_add(self._refit)  # a policy set during the allocation that reported the height is lost

    def _refit(self) -> bool:
        self._fitting = False
        adjustment = self._scroller.get_vadjustment()
        # the text's height leaves out the input's padding, which is the view's height beyond its page
        found, box = self._view.compute_bounds(self._view)
        padding = box.get_height() - adjustment.get_page_size() if found else 0
        overflowing = adjustment.get_upper() + padding > self._scroller.get_max_content_height()
        policy = Gtk.PolicyType.AUTOMATIC if overflowing else Gtk.PolicyType.NEVER
        if self._scroller.get_policy()[1] != policy:
            self._scroller.set_policy(Gtk.PolicyType.NEVER, policy)
        return GLib.SOURCE_REMOVE

    def _preedit_changed(self, _view: Gtk.TextView, preedit: str) -> None:
        self._composing = bool(preedit)

    def _key(self, _controller: Gtk.EventControllerKey, keyval: int, _keycode: int,
             state: Gdk.ModifierType) -> bool:
        if self._composing:
            return False  # an input method is composing; Enter and the arrows are its keys
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and not state & Gdk.ModifierType.SHIFT_MASK:
            self._submit()
            return True
        cursor = self._buffer.get_iter_at_mark(self._buffer.get_insert())
        if keyval == Gdk.KEY_Up and cursor.get_line() == 0 and (self._cursor is not None or not self.text):
            return self._browse(-1)
        if keyval == Gdk.KEY_Down and self._cursor is not None and cursor.get_line() == self._buffer.get_line_count() - 1:
            return self._browse(1)
        return False

    def _browse(self, step: int) -> bool:
        if not self._history:
            return False
        target = (len(self._history) if self._cursor is None else self._cursor) + step
        if target < 0:
            return True
        if target >= len(self._history):
            self._buffer.set_text("")  # only an empty field starts a walk, so its end empties the field again
        else:
            self._buffer.set_text(self._history[target])
            self._cursor = target  # after the text, whose change ends a walk
        self._buffer.place_cursor(self._buffer.get_end_iter())
        return True
