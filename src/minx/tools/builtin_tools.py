"""Local tools the model calls: the strict function tools, the freeform run_python, and the approvals they ask for."""

from __future__ import annotations

import datetime as dt
import itertools
import json
import os
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from zoneinfo import ZoneInfo

from minx import memory
from minx.tools import arith, jobs, news

FUNCTION_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "name": "get_local_time",
        "description": "Current date and time, optionally in a specific IANA timezone.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "timezone": {
                    "type": ["string", "null"],
                    "description": "IANA name like Europe/Berlin; null uses the system timezone.",
                },
            },
            "required": ["timezone"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "read_file",
        "description": (
            "Read a UTF-8 text file from the user's machine, optionally a line range. "
            "Only regular files are read, and one outside the output folder needs the "
            "user's approval, which they may have given in advance."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path, or relative to the output folder."},
                "start_line": {
                    "type": ["integer", "null"],
                    "description": "1-based first line to include; null starts at the top.",
                },
                "end_line": {
                    "type": ["integer", "null"],
                    "description": "1-based last line to include; null reads to the end.",
                },
            },
            "required": ["path", "start_line", "end_line"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "list_dir",
        "description": (
            "List directory entries, marking subdirectories with a trailing slash. A "
            "directory outside the output folder needs the user's approval, which they "
            "may have given in advance."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute path, or relative to the output folder."},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "calc",
        "description": "Evaluate an arithmetic expression (+ - * / // % ** and parentheses); integers stay exact, / gives a float.",
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "E.g. (2**32 - 1) / 7"},
            },
            "required": ["expression"],
            "additionalProperties": False,
        },
    },
]

# Freeform custom tool: input arrives as raw text, not JSON.
PYTHON_TOOL_DEFINITION: dict = {
    "type": "custom",
    "name": "run_python",
    "description": (
        "Run a Python script on the user's machine and get back stdout, stderr and "
        "the exit code. Send raw Python source as the tool input, no markdown fences. "
        "It runs isolated in the output folder: relative paths land there, a module "
        "sitting there is not importable, and it reads no standard input. Every run "
        "is approval-gated, though the user may have "
        "approved all runs in advance; it runs to completion unless they interrupt "
        "it. Use the shell tool for work you want backgrounded."
    ),
}

_workdir: Path | None = None


def configure(workdir: Path) -> None:
    """Sets the output folder relative paths resolve against and scripts run in."""
    global _workdir
    _workdir = workdir


def workdir() -> Path | None:
    """The output folder scripts run in, created on demand; None when unconfigured."""
    if _workdir is not None:
        _workdir.mkdir(parents=True, exist_ok=True)
    return _workdir


def resolve_path(raw: str) -> Path:
    """An absolute path stands; a relative one resolves against the output folder."""
    path = Path(raw).expanduser()
    if path.is_absolute() or _workdir is None:
        return path
    return _workdir / path


def _outside_output_folder(raw: str) -> Path | None:
    """The path with symlinks resolved when it lies outside the output folder, else None; with no folder configured, every path does."""
    target = resolve_path(raw).resolve()
    if _workdir is not None:
        root = _workdir.resolve()
        if target == root or root in target.parents:
            return None
    return target


def _read_approval(args: dict) -> str | None:
    target = _outside_output_folder(args["path"])
    return None if target is None else f"read {target}?"


def _list_approval(args: dict) -> str | None:
    target = _outside_output_folder(args["path"])
    return None if target is None else f"list {target}?"


# the function tools that ask before running, each by its own rule
_APPROVALS: dict[str, Callable[[dict], str | None]] = {
    "read_file": _read_approval,
    "list_dir": _list_approval,
}


def approval(name: str, arguments: str) -> str | None:
    """The question a function call needs a yes to before it runs, or None when it runs unasked."""
    rule = _APPROVALS.get(name)
    if rule is None:
        return None
    args = parse_arguments(arguments)
    if isinstance(args, str):
        return None  # nothing runs: call_function answers the malformed arguments
    try:
        return rule(args)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return f"run {name}({arguments})?"  # a rule that cannot decide asks rather than lets it through


def _get_local_time(args: dict) -> str:
    tz = args.get("timezone")
    now = dt.datetime.now(ZoneInfo(tz)) if tz else dt.datetime.now().astimezone()
    return now.strftime("%Y-%m-%d %H:%M:%S %Z (%z)")


def _read_file(args: dict) -> str:
    # non-blocking, so a FIFO opens at once and the check below refuses it instead of waiting for a writer
    fd = os.open(resolve_path(args["path"]), os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file; directories, devices, pipes and sockets are not read")
        start, end = args.get("start_line"), args.get("end_line")
        # clamp to the 1-based contract: a zero or negative bound must not index from the end like a bare slice
        lo = max(1, start) - 1 if start is not None else 0
        hi = end if end is not None and end >= 0 else None
        # binary lines end at \n alone, as grep -n and apply_patch count them; iteration stops at the range's end, and only its lines are decoded
        with open(fd, "rb", closefd=False) as fh:
            text = "".join(line.decode("utf-8") for line in itertools.islice(fh, lo, hi))
    finally:
        os.close(fd)  # the one owner of the descriptor, so it closes once on every path
    return text.replace("\r\n", "\n")  # a CRLF reads as LF; a lone CR inside a line stays


def _list_dir(args: dict) -> str:
    entries = sorted(resolve_path(args["path"]).iterdir())
    return "\n".join(e.name + ("/" if e.is_dir() else "") for e in entries) or "(empty)"


def isolated(argv: list[str], cwd: Path | None = None, given: str = "") -> subprocess.CompletedProcess[str]:
    """Runs this interpreter on argv, with given as its whole input, until it exits; Ctrl+C ends it and everything it started."""
    # files, not pipes: a process the child leaves behind holds a pipe open, and reading to its end would wait that process out
    with (
        tempfile.TemporaryFile() as stdin,
        tempfile.NamedTemporaryFile() as out,
        tempfile.NamedTemporaryFile() as err,
    ):
        stdin.write(given.encode("utf-8", "replace"))
        stdin.seek(0)
        proc = subprocess.Popen(
            # -I: a json.py the model left in the output folder must not shadow what reviewed code imports; UTF-8 whatever the locale
            [sys.executable, "-I", "-X", "utf8", *argv],
            stdin=stdin,  # the terminal's input is the user's, and input() must end rather than wait on it
            stdout=out,
            stderr=err,
            start_new_session=True,
            cwd=cwd,
        )
        try:
            proc.wait()
        except BaseException:
            jobs.kill_group(proc)
            raise
        # opened again by name: a process left behind writes at the offset out and err share with it, which a read through them would move
        texts = [Path(stream.name).read_text(encoding="utf-8", errors="replace") for stream in (out, err)]
    return subprocess.CompletedProcess(proc.args, proc.returncode, *texts)


def _calc(args: dict) -> str:
    # a subprocess keeps Ctrl+C reachable where an in-process pow() would freeze the REPL; the interrupt is the bound
    try:
        proc = isolated([arith.__file__, args["expression"]])
    except (OSError, ValueError) as exc:
        # the expression rides argv, so an oversized one or an embedded NUL fails at spawn
        return f"error: expression could not be run: {type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()
        return f"error: {detail[-1] if detail else 'evaluation failed'}"
    return proc.stdout


_MODULE_TOOLS = (news, jobs)

_HANDLERS = {
    "get_local_time": _get_local_time,
    "read_file": _read_file,
    "list_dir": _list_dir,
    "calc": _calc,
}
_HANDLERS.update(memory.HANDLERS)
_HANDLERS.update({mod.TOOL["name"]: mod.run for mod in _MODULE_TOOLS})

EPHEMERAL_TOOLS = frozenset(
    mod.TOOL["name"] for mod in _MODULE_TOOLS if getattr(mod, "EPHEMERAL", False)
)


def function_names() -> frozenset[str]:
    """Every function tool name this module answers, as the handler table holds it now."""
    return frozenset(_HANDLERS)


def parse_arguments(arguments: str) -> dict | str:
    """A function call's arguments as a dict, or the error text that tells the model why they are not one."""
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        return f"error: arguments were not valid JSON: {exc}"
    except RecursionError:
        # json recurses per nesting level with per-interpreter headroom; the model gets feedback either way
        return "error: arguments are nested too deeply to parse"
    if not isinstance(args, dict):
        return "error: arguments must be a JSON object"
    return args


def call_function(name: str, arguments: str) -> str:
    """Runs one function call; errors return as strings the model can react to."""
    args = parse_arguments(arguments)
    if isinstance(args, str):
        return args
    handler = _HANDLERS.get(name)
    if handler is None:
        return f"error: unknown function {name!r}"
    try:
        return handler(args)
    except Exception as exc:
        return f"error: {type(exc).__name__}: {exc}"


def python_source(code: str) -> str:
    """Python source with CRLF and lone CR as LF, which is how the interpreter reads them, so the reviewed text is the text that runs."""
    return code.replace("\r\n", "\n").replace("\r", "\n")


def run_python(code: str) -> str:
    """Runs the script executors approved to completion in the output folder, where whatever it writes lands."""
    try:
        proc = isolated(["-c", code], workdir())
    except (OSError, ValueError) as exc:
        return f"error: the script could not be run: {type(exc).__name__}: {exc}"
    parts = [f"exit_code: {proc.returncode}"]
    if proc.stdout:
        parts.append(f"stdout:\n{proc.stdout}")
    if proc.stderr:
        parts.append(f"stderr:\n{proc.stderr}")
    return "\n".join(parts)
