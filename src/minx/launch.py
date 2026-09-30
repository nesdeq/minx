"""The minx command: this platform's window, or the terminal REPL when the bare --cli token is in argv."""

from __future__ import annotations

import sys

CLI_FLAG = "--cli"


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else list(argv)
    if CLI_FLAG in args:
        from minx import cli

        cli.main(args)
        return
    if sys.platform == "darwin":
        from minx.macos import main as window
    else:
        try:
            from minx.gtk.app import main as window
        except (ImportError, ValueError) as exc:
            # ValueError is gi.require_version naming a GTK library that is not installed
            print(f"minx: the GTK window cannot load ({exc}); minx --cli runs in this terminal", file=sys.stderr)
            raise SystemExit(1) from None

    raise SystemExit(window(args))


if __name__ == "__main__":
    main()
