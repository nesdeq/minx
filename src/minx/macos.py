"""The macOS window: hands argv to the SwiftUI app, naming the interpreter it must run minx with."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_ENV = "MINX_APP"
PYTHON_ENV = "MINX_PYTHON"
BUNDLE = Path("Minx.app") / "Contents" / "MacOS" / "Minx"


def roots() -> tuple[Path, ...]:
    """Where install.sh puts the app, then where MINX_APP_DIR=~/Applications puts it; asked at call time, not import."""
    return (Path("/Applications"), Path.home() / "Applications")


def bundles() -> tuple[Path, ...]:
    """Where the app may be: $MINX_APP alone when set, else both Applications folders; raises RuntimeError for an unknown ~user."""
    override = os.environ.get(APP_ENV)
    if override:
        return (Path(override).expanduser(),)
    return tuple(root / BUNDLE for root in roots())


def binary() -> Path | None:
    """The first of those that is a file there to run."""
    return next((app for app in bundles() if app.is_file() and os.access(app, os.X_OK)), None)


def main(argv: list[str]) -> int:
    if not sys.executable:
        print("minx: this Python cannot name its own interpreter, which the app runs minx with", file=sys.stderr)
        return 1
    try:
        app = binary()
        looked = " or ".join(str(path) for path in bundles())
    except RuntimeError as exc:  # Path.expanduser on an unknown ~user in $MINX_APP
        print(f"minx: ${APP_ENV} does not name a path: {exc}", file=sys.stderr)
        return 1
    if app is None:
        print(f"minx: no app at {looked}; run ./install.sh", file=sys.stderr)
        return 1
    try:
        os.execve(app, [str(app), *argv], {**os.environ, PYTHON_ENV: sys.executable})  # noqa: S606
    except OSError as exc:  # execve replaces this process on success and only ever comes back by raising
        print(f"minx: cannot start {app}: {exc}", file=sys.stderr)
        return 1
