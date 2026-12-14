"""The minx command's one decision: this platform's window, the terminal under --cli, or a program's bridge under --bridge."""

from __future__ import annotations

import os
import subprocess
import sys
import types

import pytest

from minx import __version__, cli, launch

# the bound test_jobs.py's waits use; a window that opened anyway would otherwise hold the run forever
WAIT_SECONDS = 5.0


@pytest.fixture
def dispatch(monkeypatch):
    """Records which variant ran with which argv; both windows are stand-in modules, so no gi or built app is reached."""
    seen: list[tuple[str, list[str]]] = []

    def window(name):
        def run(argv):
            seen.append((name, argv))
            return 3
        return run

    for name, path in (("gtk", "minx.gtk.app"), ("macos", "minx.macos")):
        module = types.ModuleType(path)
        module.main = window(name)
        monkeypatch.setitem(sys.modules, path, module)
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(("cli", argv)))
    monkeypatch.setattr(sys, "platform", "linux")
    return seen


def test_a_bare_command_opens_the_window(dispatch):
    with pytest.raises(SystemExit) as exited:
        launch.main([])
    assert exited.value.code == 3  # the window's own exit code, unchanged
    assert dispatch == [("gtk", [])]


def test_darwin_opens_the_swiftui_app_instead(dispatch, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(SystemExit) as exited:
        launch.main(["--stats"])
    assert exited.value.code == 3
    assert dispatch == [("macos", ["--stats"])]


def test_switches_reach_the_window_untouched(dispatch):
    with pytest.raises(SystemExit):
        launch.main(["--model", "gpt-5.6-sol", "--effort", "xhigh"])
    assert dispatch == [("gtk", ["--model", "gpt-5.6-sol", "--effort", "xhigh"])]


def test_cli_runs_the_terminal_repl_with_the_same_switches(dispatch, monkeypatch):
    launch.main(["--cli", "--effort", "low"])
    monkeypatch.setattr(sys, "platform", "darwin")
    launch.main(["--prompt", "hi", "--cli"])  # the platform never reaches the decision
    assert dispatch == [
        ("cli", ["--cli", "--effort", "low"]),  # the parser knows the flag, so it passes through
        ("cli", ["--prompt", "hi", "--cli"]),
    ]


def test_bridge_serves_a_program_before_any_other_variant(dispatch, monkeypatch):
    from minx import bridge

    monkeypatch.setattr(bridge, "serve", lambda argv: dispatch.append(("bridge", argv)))
    monkeypatch.setitem(sys.modules, "minx.gtk.app", None)  # a machine without GTK still serves
    launch.main(["--bridge", "--effort", "low"])
    launch.main(["--cli", "--bridge", "--help"])  # stdout is the protocol, so even --help is the bridge's to answer
    assert dispatch == [("bridge", ["--bridge", "--effort", "low"]), ("bridge", ["--cli", "--bridge", "--help"])]


def test_only_the_bare_token_is_the_mode_switch(dispatch):
    with pytest.raises(SystemExit):
        launch.main(["--prompt=--cli"])
    assert dispatch == [("gtk", ["--prompt=--cli"])]


def test_without_an_argv_it_reads_the_command_line(dispatch, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["minx", "--cli", "--stats"])
    launch.main()
    assert dispatch == [("cli", ["--cli", "--stats"])]


def test_a_window_that_cannot_load_says_so_and_points_at_the_terminal(dispatch, monkeypatch, capsys):
    # without PyGObject or GTK 4 the import dies in gi; a traceback named neither the cause nor the way out
    monkeypatch.setitem(sys.modules, "minx.gtk.app", None)  # an import of it raises ImportError
    with pytest.raises(SystemExit) as exited:
        launch.main([])
    assert exited.value.code == 1
    err = capsys.readouterr().err
    assert "the GTK window cannot load" in err and "minx --cli" in err


def test_a_gtk_library_that_is_not_installed_says_so_too(dispatch, monkeypatch, capsys):
    # PyGObject without a typelib: gi.require_version raises ValueError where the window module loads
    module = types.ModuleType("minx.gtk.app")

    def missing(name):
        raise ValueError("Namespace Adw not available")

    module.__getattr__ = missing
    monkeypatch.setitem(sys.modules, "minx.gtk.app", module)
    with pytest.raises(SystemExit) as exited:
        launch.main([])
    assert exited.value.code == 1
    err = capsys.readouterr().err
    assert "the GTK window cannot load (Namespace Adw not available)" in err and "minx --cli" in err


def test_version_prints_without_loading_the_window(dispatch, monkeypatch, capsys):
    # on a machine without PyGObject the GTK import fails, and a switch that only prints must not depend on it
    monkeypatch.setitem(sys.modules, "minx.gtk.app", None)
    with pytest.raises(SystemExit) as exited:
        launch.main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"minx {__version__}\n"
    assert dispatch == []


def test_help_prints_the_switches_without_loading_the_window(dispatch, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "minx.gtk.app", None)
    for flag in ("--help", "-h"):
        with pytest.raises(SystemExit) as exited:
            launch.main(["--effort", "low", flag])  # the flag counts wherever it stands among the switches
        assert exited.value.code == 0
    out = capsys.readouterr().out
    assert out.count("usage: minx") == 2 and "--cli" in out
    assert dispatch == []


def test_on_macos_the_print_switches_never_reach_the_app(dispatch, monkeypatch, capsys):
    # the handoff has no gate of its own: this one, ahead of the platform branch, is the only one
    monkeypatch.setattr(sys, "platform", "darwin")
    for flag in ("--version", "--help", "-h"):
        with pytest.raises(SystemExit) as exited:
            launch.main([flag])
        assert exited.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith(f"minx {__version__}\n") and out.count("usage: minx") == 2
    assert dispatch == []


def test_the_gtk_entry_point_answers_the_print_switches_through_the_same_gate(capsys):
    # python -m minx.gtk comes past the minx command, so the window's own main must not open one for a switch that only prints
    pytest.importorskip("gi")
    try:
        from minx.gtk import app
    except (ImportError, ValueError) as exc:
        pytest.skip(f"the GTK window cannot load here: {exc}")
    with pytest.raises(SystemExit) as exited:
        app.main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"minx {__version__}\n"


def test_the_window_without_a_display_says_so_and_points_at_the_terminal():
    pytest.importorskip("gi")
    try:
        # every library the child pins, as test_protocol loads it; no display is needed
        from minx.gtk import app  # noqa: F401
    except (ImportError, ValueError) as exc:
        pytest.skip(f"the GTK window cannot load here: {exc}")
    env = {key: value for key, value in os.environ.items() if key != "DISPLAY"}
    # an unreachable socket: with WAYLAND_DISPLAY merely unset, GTK tries wayland-0 and opens a real window
    env |= {"WAYLAND_DISPLAY": "minx-test-no-such-display", "GDK_BACKEND": "wayland"}
    result = subprocess.run(
        [sys.executable, "-c", "import sys; from minx.gtk.app import main; sys.exit(main([]))"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, check=False, timeout=WAIT_SECONDS,
    )
    assert result.returncode == 1
    assert "there is no display" in result.stderr and "minx --cli" in result.stderr
    assert "Traceback" not in result.stderr
