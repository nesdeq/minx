"""The minx command's one decision: the GTK window, or the terminal under --cli."""

from __future__ import annotations

import sys
import types

import pytest

from minx import cli, launch


@pytest.fixture
def dispatch(monkeypatch):
    """Records which variant ran and the argv it was handed; the window stands
    in as a module, so the lazy import never reaches gi."""
    seen: list[tuple[str, list[str]]] = []

    def window(argv):
        seen.append(("window", argv))
        return 3

    module = types.ModuleType("minx.gtk.app")
    module.main = window
    monkeypatch.setitem(sys.modules, "minx.gtk.app", module)
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(("cli", argv)))
    return seen


def test_a_bare_command_opens_the_window(dispatch):
    with pytest.raises(SystemExit) as exited:
        launch.main([])
    assert exited.value.code == 3  # the window's own exit code, unchanged
    assert dispatch == [("window", [])]


def test_switches_reach_the_window_untouched(dispatch):
    with pytest.raises(SystemExit):
        launch.main(["--model", "gpt-5.6-sol", "--effort", "xhigh"])
    assert dispatch == [("window", ["--model", "gpt-5.6-sol", "--effort", "xhigh"])]


def test_cli_runs_the_terminal_repl_with_the_same_switches(dispatch):
    launch.main(["--cli", "--effort", "low"])
    launch.main(["--prompt", "hi", "--cli"])
    assert dispatch == [
        ("cli", ["--cli", "--effort", "low"]),  # the parser knows the flag, so it passes through
        ("cli", ["--prompt", "hi", "--cli"]),
    ]


def test_only_the_bare_token_is_the_mode_switch(dispatch):
    with pytest.raises(SystemExit):
        launch.main(["--prompt=--cli"])
    assert dispatch == [("window", ["--prompt=--cli"])]


def test_without_an_argv_it_reads_the_command_line(dispatch, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["minx", "--cli", "--stats"])
    launch.main()
    assert dispatch == [("cli", ["--cli", "--stats"])]
