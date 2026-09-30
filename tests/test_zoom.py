"""Text zoom: steps and limits, the resolution GTK gets, the file it is kept in, and the menu row."""

from __future__ import annotations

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

from minx.gtk import window, zoom  # noqa: E402

DPI = "gtk-xft-dpi"


def desktop_dpi(display: Gdk.Display) -> int:
    value = GObject.Value(int)
    found = display.get_setting(DPI, value) and value.get_int() > 0
    return value.get_int() if found else 96 * 1024


@pytest.fixture
def made():
    """Every Zoom a test makes, back at normal size afterwards so GTK follows the desktop again."""
    zooms: list[zoom.Zoom] = []
    yield zooms
    for each in zooms:
        each.reset()


def make(made: list, path, errors: list) -> zoom.Zoom:
    each = zoom.Zoom(Gdk.Display.get_default(), path, errors.append)
    made.append(each)
    return each


@pytest.mark.parametrize(
    ("percent", "snapped"),
    [
        (100, 100), (104, 100), (106, 110), (49, 50), (10, 50), (-20, 50), (400, 400), (1234, 400),
        # a tie goes up, as in the macOS window; rounding half to even would take 105 and 125 down
        (105, 110), (115, 120), (125, 130), (95, 100),
    ],
)
def test_snap(percent, snapped):
    assert zoom.snap(percent) == snapped


def test_steps_scale_the_desktop_resolution_and_are_remembered(made, tmp_path):
    display = Gdk.Display.get_default()
    settings = Gtk.Settings.get_for_display(display)
    normal = settings.props.gtk_xft_dpi
    path = tmp_path / "config" / "minx" / "settings.ini"
    errors: list[str] = []
    first = make(made, path, errors)
    assert first.props.percent == zoom.DEFAULT
    assert settings.props.gtk_xft_dpi == normal
    assert not path.exists()

    first.zoom_in()
    first.zoom_in()
    assert first.props.percent == 120
    assert settings.props.gtk_xft_dpi == round(desktop_dpi(display) * 1.2)
    first.zoom_out()
    assert first.props.percent == 110
    assert settings.props.gtk_xft_dpi == round(desktop_dpi(display) * 1.1)

    keys = GLib.KeyFile()
    keys.load_from_file(str(path), GLib.KeyFileFlags.NONE)
    assert keys.get_integer("text", "zoom-percent") == 110
    assert make(made, path, errors).props.percent == 110

    first.reset()
    assert settings.props.gtk_xft_dpi == normal
    assert make(made, path, errors).props.percent == zoom.DEFAULT
    assert errors == []


def test_zoom_stops_at_its_limits(made, tmp_path):
    errors: list[str] = []
    each = make(made, tmp_path / "settings.ini", errors)
    for _ in range((zoom.MAXIMUM - zoom.DEFAULT) // zoom.STEP + 2):
        each.zoom_in()
    assert each.props.percent == zoom.MAXIMUM
    for _ in range((zoom.MAXIMUM - zoom.MINIMUM) // zoom.STEP + 2):
        each.zoom_out()
    assert each.props.percent == zoom.MINIMUM
    assert errors == []


def test_a_desktop_resolution_change_is_followed_while_zoomed(made, tmp_path):
    class Desktop:
        """A desktop whose text scaling has just become 1.5."""

        def get_setting(self, name: str, value: GObject.Value) -> bool:
            value.set_int(144 * 1024)
            return name == DPI

    display = Gdk.Display.get_default()
    settings = Gtk.Settings.get_for_display(display)
    each = make(made, tmp_path / "settings.ini", [])
    each.zoom_in()
    each._display = Desktop()
    each._desktop_changed(display, "gtk-font-name")
    assert settings.props.gtk_xft_dpi == round(desktop_dpi(display) * 1.1)
    each._desktop_changed(display, DPI)
    assert settings.props.gtk_xft_dpi == round(144 * 1024 * 1.1)


def test_a_bad_file_means_normal_size_and_a_report(made, tmp_path):
    path = tmp_path / "settings.ini"
    path.write_text("[text]\nzoom-percent=big\n")
    errors: list[str] = []
    assert make(made, path, errors).props.percent == zoom.DEFAULT
    assert len(errors) == 1
    assert errors[0].startswith(f"text zoom not loaded from {path}: ")

    path.write_text("[text]\nzoom-percent=1234\n")
    assert make(made, path, errors).props.percent == zoom.MAXIMUM
    assert len(errors) == 1


def test_a_save_keeps_whatever_else_the_file_holds(made, tmp_path):
    path = tmp_path / "settings.ini"
    path.write_text("# kept\n[other]\nkey=1\n\n[text]\nzoom-percent=100\n")
    each = make(made, path, [])
    each.zoom_in()
    keys = GLib.KeyFile()
    keys.load_from_file(str(path), GLib.KeyFileFlags.KEEP_COMMENTS)
    assert keys.get_integer("text", "zoom-percent") == 110
    assert keys.get_integer("other", "key") == 1
    assert "# kept" in path.read_text()


def test_a_path_under_a_file_is_reported_on_load_and_save(made, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    path = blocker / "settings.ini"
    errors: list[str] = []
    each = make(made, path, errors)
    assert each.props.percent == zoom.DEFAULT
    each.zoom_in()
    assert each.props.percent == 110
    assert len(errors) == 2
    assert errors[0].startswith(f"text zoom not loaded from {path}: ")
    assert errors[1].startswith(f"text zoom not saved to {path}: ")


def test_the_menu_row_shows_the_level_and_names_the_actions(made, tmp_path):
    each = make(made, tmp_path / "settings.ini", [])
    row = window._zoom_controls(each)
    buttons = []
    child = row.get_first_child()
    while child is not None:
        buttons.append(child)
        child = child.get_next_sibling()
    assert [button.get_action_name() for button in buttons] == ["app.zoom-out", "app.zoom-reset", "app.zoom-in"]
    assert buttons[1].get_label() == "100%"
    each.zoom_in()
    assert buttons[1].get_label() == "110%"
    assert Gtk.PopoverMenu.new_from_model(window._menu()).add_child(row, "zoom")
