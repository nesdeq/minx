"""Widgets the chat, the markdown renderer, the settings and the dialogs share."""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, GtkSource, Pango

from minx.gtk.termtext import TermText

_SCHEMES = {False: "Adwaita", True: "Adwaita-dark"}

# changes after which a text view lays its text out anew, though the text itself is unchanged
_SETTINGS_SIGNALS = ("notify::gtk-xft-dpi", "notify::gtk-font-name")
_STYLE_SIGNALS = ("notify::monospace-font-name", "notify::document-font-name")


def text_label(text: str = "", *classes: str, markup: bool = False) -> Gtk.Label:
    """A left-aligned, wrapping, selectable label."""
    label = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True)
    if markup:
        label.set_markup(text)
    else:
        label.set_text(text)
    for css in classes:
        label.add_css_class(css)
    return label


def plain_row(row: Adw.PreferencesRow, title: str, subtitle: str | None = None) -> Adw.PreferencesRow:
    """Gives a row plain-text texts; markup goes off first, since constructor texts land before it would."""
    row.set_use_markup(False)
    row.set_title(title)
    if subtitle is not None:
        row.set_subtitle(subtitle)
    return row


def icon_button(icon: str, tooltip: str, on_click: Callable[[], None], *classes: str) -> Gtk.Button:
    button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
    for css in classes or ("flat",):
        button.add_css_class(css)
    button.connect("clicked", lambda _button: on_click())
    return button


def monospace_family() -> str:
    """The family of GNOME's monospace font, for Pango markup, which cannot use libadwaita's CSS."""
    name = Adw.StyleManager.get_default().props.monospace_font_name
    return Pango.FontDescription.from_string(name or "").get_family() or "monospace"


def source_language(name: str | None) -> GtkSource.Language | None:
    """A GtkSourceView language by id, or by the file extension the name would be."""
    if not name:
        return None
    manager = GtkSource.LanguageManager.get_default()
    return manager.get_language(name) or manager.guess_language(f"snippet.{name}", None)


def open_path(parent: Gtk.Widget, path: str, on_error: Callable[[str], None]) -> None:
    """Opens a file or folder in the desktop's handler for it."""

    def done(launcher: Gtk.FileLauncher, result: Gio.AsyncResult) -> None:
        try:
            launcher.launch_finish(result)
        except GLib.Error as exc:
            on_error(f"could not open {path}: {exc.message}")

    root = parent.get_root()
    Gtk.FileLauncher.new(Gio.File.new_for_path(path)).launch(
        root if isinstance(root, Gtk.Window) else None, None, done
    )


class Remeasure:
    """One resize of a text view once it has laid out its text, the only time its height is known."""

    def __init__(self, view: Gtk.TextView) -> None:
        self._view = view
        self._pending = False
        self._watches: list[tuple[GObject.Object, int]] = []
        view.connect("map", self._mapped)
        view.connect("unmap", self._unmapped)

    def request(self) -> None:
        if not self._pending:
            self._pending = True
            GLib.idle_add(self._run)  # idle ranks below the view's own layout pass

    def _run(self) -> bool:
        self._pending = False
        self._view.queue_resize()
        return GLib.SOURCE_REMOVE

    def _mapped(self, view: Gtk.TextView) -> None:
        self.request()
        # the font sources are app-wide, so they are watched only while the view is shown
        for source, signals in ((view.get_settings(), _SETTINGS_SIGNALS),
                                (Adw.StyleManager.get_default(), _STYLE_SIGNALS)):
            self._watches += [(source, source.connect(signal, self._font_changed)) for signal in signals]

    def _unmapped(self, _view: Gtk.TextView) -> None:
        for source, handler in self._watches:
            source.disconnect(handler)
        self._watches.clear()

    def _font_changed(self, *_args) -> None:
        self.request()


class SourceBuffer(GtkSource.Buffer):
    """A highlighting buffer that follows the light or dark style while its view is shown."""

    def __init__(self, language: str | None) -> None:
        super().__init__()
        lang = source_language(language)
        self.set_language(lang)
        self.set_highlight_syntax(lang is not None)
        self._handler = 0

    @property
    def text(self) -> str:
        return self.get_text(self.get_start_iter(), self.get_end_iter(), False)

    def append(self, text: str) -> None:
        self.insert(self.get_end_iter(), text)

    def copy_all(self) -> None:
        Gdk.Display.get_default().get_clipboard().set(self.text)

    def follow_theme(self, view: Gtk.Widget) -> None:
        view.connect("realize", self._follow)
        view.connect("unrealize", self._unfollow)

    def _follow(self, _view: Gtk.Widget) -> None:
        manager = Adw.StyleManager.get_default()
        self._handler = manager.connect("notify::dark", self._apply)
        self._apply(manager)

    def _unfollow(self, _view: Gtk.Widget) -> None:
        if self._handler:
            Adw.StyleManager.get_default().disconnect(self._handler)
            self._handler = 0

    def _apply(self, manager: Adw.StyleManager, *_args) -> None:
        scheme = GtkSource.StyleSchemeManager.get_default().get_scheme(_SCHEMES[manager.get_dark()])
        self.set_style_scheme(scheme)


class CodeView(Gtk.Box):
    """Read-only highlighted text in a card, under a title with a copy button."""

    def __init__(self, text: str, language: str | None, title: str | None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("card")
        header = Gtk.Box(spacing=6)
        header.add_css_class("code-header")
        caption = Gtk.Label(
            label=title or "", xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END
        )
        caption.add_css_class("caption")
        caption.add_css_class("dim-label")
        header.append(caption)
        self.buffer = SourceBuffer(language)
        # the button's handler holds the buffer alone: Python's collector cannot see a cycle through a child widget's handler
        header.append(icon_button("edit-copy-symbolic", "Copy", self.buffer.copy_all))
        view = GtkSource.View(
            buffer=self.buffer,
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        view.add_css_class("code-view")
        self.buffer.follow_theme(view)
        self._remeasure = Remeasure(view)
        self.buffer.set_text(text)
        self.append(header)
        self.append(view)

    def set_text(self, text: str) -> None:
        """Replaces the text; a grown tail is appended so highlighting stays incremental."""
        current = self.buffer.text
        if text == current:
            return
        if text.startswith(current):
            self.buffer.append(text[len(current):])
        else:
            self.buffer.set_text(text)
        self._remeasure.request()

    def feed(self, text: str) -> None:
        self.buffer.append(text)
        self._remeasure.request()

    def finish(self) -> None:
        """Streamed code needs no closing step."""


class TermView(Gtk.TextView):
    """Command output as a terminal leaves it: escapes dropped, carriage returns rewriting the line."""

    def __init__(self) -> None:
        super().__init__(
            editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR
        )
        self.add_css_class("term-view")
        self._term = TermText(self._insert, self._clear_line)
        self._remeasure = Remeasure(self)

    @property
    def text(self) -> str:
        buffer = self.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def feed(self, chunk: str) -> None:
        self._term.feed(chunk)

    def finish(self) -> None:
        self._term.finish()

    def reset(self, text: str) -> None:
        self.get_buffer().set_text("")
        self._term = TermText(self._insert, self._clear_line)
        self._term.feed(text)
        self._term.finish()

    def _insert(self, text: str) -> None:
        buffer = self.get_buffer()
        buffer.insert(buffer.get_end_iter(), text)
        self._remeasure.request()

    def _clear_line(self) -> None:
        buffer = self.get_buffer()
        end = buffer.get_end_iter()
        start = end.copy()
        start.set_line_offset(0)
        buffer.delete(start, end)
        self._remeasure.request()
