"""Text zoom for the whole app: GNOME's text scaling times a percentage that is saved on every change."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gi.repository import Gdk, GLib, GObject, Gtk

# GNOME Console's font scale range and step, in percent
MINIMUM = 50
MAXIMUM = 400
STEP = 10
DEFAULT = 100

_DPI = "gtk-xft-dpi"
_GTK_DEFAULT_DPI = 96 * 1024  # what GTK assumes when the desktop reports no resolution, in its 1024ths
_GROUP = "text"
_KEY = "zoom-percent"


def snap(percent: int) -> int:
    """The nearest step inside the range, a tie going up."""
    return min(MAXIMUM, max(MINIMUM, (percent + STEP // 2) // STEP * STEP))


class Zoom(GObject.Object):
    """Scales GTK's text resolution, which every font and sp length in the app follows."""

    percent = GObject.Property(type=int, default=DEFAULT, minimum=MINIMUM, maximum=MAXIMUM)

    def __init__(self, display: Gdk.Display, path: Path, on_error: Callable[[str], None]) -> None:
        super().__init__()
        self._display = display
        self._settings = Gtk.Settings.get_for_display(display)
        self._path = path
        self._on_error = on_error
        self.props.percent = self._load()
        self._apply()
        display.connect("setting-changed", self._desktop_changed)

    def zoom_in(self) -> None:
        self._set(self.props.percent + STEP)

    def zoom_out(self) -> None:
        self._set(self.props.percent - STEP)

    def reset(self) -> None:
        self._set(DEFAULT)

    def _set(self, percent: int) -> None:
        percent = snap(percent)
        if percent != self.props.percent:
            self.props.percent = percent
            self._apply()
            self._save()

    def _apply(self) -> None:
        if self.props.percent == DEFAULT:
            self._settings.reset_property(_DPI)  # the desktop's value again, which GTK then follows by itself
            return
        value = GObject.Value(int)
        found = self._display.get_setting(_DPI, value) and value.get_int() > 0
        desktop = value.get_int() if found else _GTK_DEFAULT_DPI
        self._settings.set_property(_DPI, round(desktop * self.props.percent / 100))

    def _desktop_changed(self, _display: Gdk.Display, name: str) -> None:
        if name == _DPI and self.props.percent != DEFAULT:
            self._apply()  # a value the app set no longer follows the desktop by itself

    def _load(self) -> int:
        keys = GLib.KeyFile()
        try:
            keys.load_from_file(str(self._path), GLib.KeyFileFlags.NONE)
            return snap(keys.get_integer(_GROUP, _KEY))
        except GLib.Error as exc:
            if not exc.matches(GLib.file_error_quark(), GLib.FileError.NOENT):
                self._on_error(f"text zoom not loaded from {self._path}: {exc.message}")
            return DEFAULT

    def _save(self) -> None:
        keys = GLib.KeyFile()
        try:
            keys.load_from_file(str(self._path), GLib.KeyFileFlags.KEEP_COMMENTS)  # the zoom is rewritten, the rest kept
        except GLib.Error:
            pass  # absent, or unreadable as _load reported: the zoom alone is written
        keys.set_integer(_GROUP, _KEY, self.props.percent)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            keys.save_to_file(str(self._path))  # GLib replaces the file atomically
        except GLib.Error as exc:
            self._on_error(f"text zoom not saved to {self._path}: {exc.message}")
        except OSError as exc:
            self._on_error(f"text zoom not saved to {self._path}: {exc}")
