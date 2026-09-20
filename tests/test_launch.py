"""The minx command's one decision: this platform's window, or the terminal under --cli."""

from __future__ import annotations

import sys
import types

import pytest

from minx import cli, launch


@pytest.fixture
def dispatch(monkeypatch):
    """Records which variant ran and the argv it was handed; both windows stand
    in as modules, so the lazy import never reaches gi or a built app."""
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


def test_only_the_bare_token_is_the_mode_switch(dispatch):
    with pytest.raises(SystemExit):
        launch.main(["--prompt=--cli"])
    assert dispatch == [("gtk", ["--prompt=--cli"])]


def test_without_an_argv_it_reads_the_command_line(dispatch, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["minx", "--cli", "--stats"])
    launch.main()
    assert dispatch == [("cli", ["--cli", "--stats"])]
