"""The macOS handoff: which app runs, and what it is told about this install."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from minx import macos


def test_the_bundle_is_the_default_and_the_env_overrides_it(monkeypatch, tmp_path):
    monkeypatch.delenv(macos.APP_ENV, raising=False)
    assert macos.binary() == macos.BUNDLE
    monkeypatch.setenv(macos.APP_ENV, str(tmp_path / "Other.app" / "Contents" / "MacOS" / "Minx"))
    assert macos.binary() == tmp_path / "Other.app" / "Contents" / "MacOS" / "Minx"
    monkeypatch.setenv(macos.APP_ENV, "~/elsewhere/Minx")
    assert macos.binary() == Path.home() / "elsewhere" / "Minx"


def test_a_missing_app_reports_where_it_looked(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(macos.APP_ENV, str(tmp_path / "absent"))
    assert macos.main([]) == 1
    error = capsys.readouterr().err
    assert str(tmp_path / "absent") in error and "install.sh" in error


def test_the_app_is_handed_argv_and_this_installs_interpreter(monkeypatch, tmp_path):
    app = tmp_path / "Minx"
    app.write_text("#!/bin/sh\n")
    app.chmod(0o755)
    monkeypatch.setenv(macos.APP_ENV, str(app))
    monkeypatch.setenv("PATH", "/usr/bin")  # the rest of the environment carries through
    seen: dict = {}
    monkeypatch.setattr(os, "execve", lambda path, argv, env: seen.update(
        path=path, argv=argv, env=env
    ))
    macos.main(["--effort", "low"])
    assert seen["argv"] == [str(app), "--effort", "low"]
    assert seen["env"][macos.PYTHON_ENV] == sys.executable
    assert seen["env"]["PATH"] == "/usr/bin"


def test_help_prints_the_switches_instead_of_opening_the_app(monkeypatch, capsys):
    # the same promise the GTK window makes: --help is minx's parser, not a window
    monkeypatch.setattr(os, "execve", lambda *args: pytest.fail("the app must not start"))
    for flag in ("--help", "-h"):
        with pytest.raises(SystemExit) as exited:
            macos.main([flag])
        assert exited.value.code == 0
    assert "--cli" in capsys.readouterr().out


def test_a_failed_exec_is_reported_not_raised(monkeypatch, tmp_path, capsys):
    app = tmp_path / "Minx"
    app.write_text("")
    app.chmod(0o755)
    monkeypatch.setenv(macos.APP_ENV, str(app))

    def boom(*args):
        raise OSError("Exec format error")

    monkeypatch.setattr(os, "execve", boom)
    assert macos.main([]) == 1
    assert "Exec format error" in capsys.readouterr().err
