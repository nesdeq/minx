"""The macOS handoff: which app runs, and what it is told about this install."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from minx import macos


def _install(folder: Path) -> Path:
    app = folder / macos.BUNDLE
    app.parent.mkdir(parents=True, exist_ok=True)
    app.write_text("#!/bin/sh\n")
    app.chmod(0o755)
    return app


def test_it_looks_in_both_applications_folders(monkeypatch):
    monkeypatch.delenv(macos.APP_ENV, raising=False)
    assert macos.bundles() == (
        Path("/Applications") / macos.BUNDLE,
        Path.home() / "Applications" / macos.BUNDLE,
    )


def test_the_env_names_the_app_outright(monkeypatch):
    monkeypatch.setenv(macos.APP_ENV, "~/elsewhere/Minx")
    assert macos.bundles() == (Path.home() / "elsewhere" / "Minx",)


def test_the_shared_folder_wins_and_the_users_own_is_found_too(monkeypatch, tmp_path):
    monkeypatch.delenv(macos.APP_ENV, raising=False)
    shared, mine = tmp_path / "system", tmp_path / "home"
    monkeypatch.setattr(macos, "roots", lambda: (shared, mine))
    assert macos.binary() is None  # nothing installed in either
    own = _install(mine)
    assert macos.binary() == own  # a copy for this account alone is found
    everyones = _install(shared)
    assert macos.binary() == everyones  # and the one install.sh puts in /Applications comes first


def test_the_home_folder_is_read_when_asked_not_at_import(monkeypatch, tmp_path):
    monkeypatch.delenv(macos.APP_ENV, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert macos.bundles()[1] == tmp_path / "Applications" / macos.BUNDLE


def test_a_folder_where_the_app_should_be_is_not_the_app(monkeypatch, tmp_path):
    # a directory passes the executable check, and exec would then fail on it
    monkeypatch.delenv(macos.APP_ENV, raising=False)
    monkeypatch.setattr(macos, "roots", lambda: (tmp_path,))
    (tmp_path / macos.BUNDLE).mkdir(parents=True)
    assert macos.binary() is None


def test_an_unknown_home_in_minx_app_is_reported(monkeypatch, capsys):
    monkeypatch.setenv(macos.APP_ENV, "~nosuchuser123456xyz/Minx")
    assert macos.main([]) == 1
    assert "$MINX_APP does not name a path" in capsys.readouterr().err


def test_an_interpreter_that_cannot_name_itself_is_reported(monkeypatch, capsys):
    monkeypatch.setattr(macos.sys, "executable", "")
    monkeypatch.setattr(os, "execve", lambda *args: pytest.fail("the app must not start"))
    assert macos.main([]) == 1
    assert "cannot name its own interpreter" in capsys.readouterr().err


def test_version_prints_instead_of_opening_the_app(monkeypatch, capsys):
    monkeypatch.setattr(os, "execve", lambda *args: pytest.fail("the app must not start"))
    with pytest.raises(SystemExit) as exited:
        macos.main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out.startswith("minx ")


def test_a_missing_app_reports_everywhere_it_looked(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv(macos.APP_ENV, raising=False)
    monkeypatch.setattr(macos, "roots", lambda: (tmp_path / "system", tmp_path / "home"))
    assert macos.main([]) == 1
    error = capsys.readouterr().err
    assert str(tmp_path / "home" / macos.BUNDLE) in error
    assert str(tmp_path / "system" / macos.BUNDLE) in error
    assert "install.sh" in error


def test_the_app_is_handed_argv_and_this_installs_interpreter(monkeypatch, tmp_path):
    app = _install(tmp_path)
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
    monkeypatch.setenv(macos.APP_ENV, str(_install(tmp_path)))

    def boom(*args):
        raise OSError("Exec format error")

    monkeypatch.setattr(os, "execve", boom)
    assert macos.main([]) == 1
    assert "Exec format error" in capsys.readouterr().err
