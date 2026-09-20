"""The minx command: this platform's window, or the terminal REPL under --cli.

Every variant takes the same switches, so argv passes through untouched; --cli is
a flag of minx's own parser, which is what puts it in --help and lets the CLI
swallow it. Only the bare token counts, so --prompt=--cli still means the text.
"""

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
        from minx.gtk.app import main as window

    raise SystemExit(window(args))


if __name__ == "__main__":
    main()
