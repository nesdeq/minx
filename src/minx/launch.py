"""The minx command: this platform's window, the terminal REPL under the bare --cli token, or a program's bridge under --bridge."""

from __future__ import annotations

import sys

CLI_FLAG = "--cli"
BRIDGE_FLAG = "--bridge"
# switches that print and exit, which minx's own parser answers instead of any window
_PRINT_FLAGS = ("-h", "--help", "--version")


def answer_print_flags(args: list[str]) -> None:
    """Has minx's own parser answer a switch that prints and exits; the CLI's stack is imported for that alone."""
    if any(flag in args for flag in _PRINT_FLAGS):
        from minx import cli

        cli.parse_args(args)  # argparse prints minx's switches or version and exits


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else list(argv)
    # first: stdout is the protocol from here on, so even --help prints to stderr
    if BRIDGE_FLAG in args:
        from minx import bridge

        bridge.serve(args)
        return
    if CLI_FLAG in args:
        from minx import cli

        cli.main(args)
        return
    # before any window loads: the GTK import needs PyGObject, which printing the version or the switches must not
    answer_print_flags(args)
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
