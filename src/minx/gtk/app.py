"""The window's entry point: an Adwaita application around one minx session."""

from __future__ import annotations

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GtkSource", "5")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, GtkSource  # noqa: E402

from minx.gtk import APP_ID, APP_NAME  # noqa: E402
from minx.gtk.window import MainWindow  # noqa: E402
from minx.gtk.zoom import MAXIMUM, MINIMUM, Zoom  # noqa: E402

# the app icon ships in the package, so a checkout that was never installed still shows it
ICONS = Path(__file__).with_name("icons")
# the window's own text zoom; minx's settings live in the memory dir, so /set reset leaves this file alone
ZOOM_FILE = Path(GLib.get_user_config_dir()) / "minx" / "settings.ini"

# switches that print and exit, which minx's own parser answers instead of a window opening
_PRINT_FLAGS = ("-h", "--help", "--version")

_ACCELERATORS = {
    "app.quit": ["<Control>q"],
    "win.toggle-sidebar": ["F9"],
    "win.attach": ["<Control>o"],
    "win.shortcuts": ["<Control>question"],
    "app.zoom-in": ["<Control>plus", "<Control>equal", "<Control>KP_Add", "ZoomIn"],
    "app.zoom-out": ["<Control>minus", "<Control>KP_Subtract", "ZoomOut"],
    "app.zoom-reset": ["<Control>0", "<Control>KP_0"],
}


class Application(Adw.Application):
    def __init__(self, argv: list[str]) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self._argv = argv
        self.window: MainWindow | None = None
        self.zoom: Zoom | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        GtkSource.init()
        display = Gdk.Display.get_default()
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        Gtk.IconTheme.get_for_display(display).add_search_path(str(ICONS))
        Gtk.Window.set_default_icon_name(APP_ID)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda _action, _param: self.window and self.window.close())
        self.add_action(quit_action)
        self.zoom = Zoom(display, ZOOM_FILE, self.report)
        for name, step in (("zoom-in", self.zoom.zoom_in), ("zoom-out", self.zoom.zoom_out),
                           ("zoom-reset", self.zoom.reset)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _param, step=step: step())
            self.add_action(action)
        self.zoom.connect("notify::percent", self._sync_zoom)
        self._sync_zoom()
        for action, accelerators in _ACCELERATORS.items():
            self.set_accels_for_action(action, accelerators)

    def do_activate(self) -> None:
        if self.window is None:
            self.window = MainWindow(self, self._argv)
        self.window.present()

    def _sync_zoom(self, *_args) -> None:
        assert self.zoom is not None
        percent = self.zoom.props.percent
        self.lookup_action("zoom-in").set_enabled(percent < MAXIMUM)
        self.lookup_action("zoom-out").set_enabled(percent > MINIMUM)

    def report(self, text: str) -> None:
        """A problem outside minx: a toast once the window is up, stderr before."""
        if self.window is not None:
            self.window.toast(text)
        else:
            print(f"minx: {text}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    """Takes minx's own switches; the window holds one minx session started with them."""
    args = sys.argv[1:] if argv is None else list(argv)
    if any(flag in args for flag in _PRINT_FLAGS):
        # imported here alone: the window itself never needs the CLI's stack
        from minx import cli

        cli.parse_args(args)  # argparse prints minx's switches or version and exits
    if Gdk.Display.get_default() is None:
        # importing Gtk already tried to open one; without it the app would die on its first widget
        print("minx: there is no display to open a window on; minx --cli runs in this terminal", file=sys.stderr)
        return 1
    # the program name is the X11 window class, so it matches the app ID and the desktop entry too
    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)
    app = Application(args)
    app.register(None)
    if app.get_is_remote() and args:
        print("minx is already running: its window comes forward and these switches are ignored",
              file=sys.stderr)
    return app.run(sys.argv[:1])
