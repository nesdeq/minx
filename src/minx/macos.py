"""The macOS window: hands argv to the SwiftUI app, naming the interpreter it must run minx with.

The app is a separate binary, so it cannot read sys.executable off a running
minx the way the GTK window does. Launched from a shell it is told here;
launched from the Dock it falls back to what install.sh recorded.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_ENV = "MINX_APP"
PYTHON_ENV = "MINX_PYTHON"
BUNDLE = Path.home() / "Applications" / "Minx.app" / "Contents" / "MacOS" / "Minx"
_HELP_FLAGS = ("-h", "--help")


def binary() -> Path:
    """The app to run: $MINX_APP when set, else the installed bundle."""
    override = os.environ.get(APP_ENV)
    return Path(override).expanduser() if override else BUNDLE


def main(argv: list[str]) -> int:
    if any(flag in argv for flag in _HELP_FLAGS):
        # imported here alone: the handoff itself never needs the CLI's stack
        from minx import cli

        cli.parse_args(argv)  # argparse prints minx's switches and exits
    app = binary()
    if not os.access(app, os.X_OK):
        print(f"minx: no app at {app}; run ./install.sh", file=sys.stderr)
        return 1
    try:
        os.execve(app, [str(app), *argv], {**os.environ, PYTHON_ENV: sys.executable})  # noqa: S606
    except OSError as exc:  # execve replaces this process, so a return means it failed
        print(f"minx: cannot start {app}: {exc}", file=sys.stderr)
        return 1
    return 1
