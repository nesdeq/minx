"""Local tools the model can call: strict function tools plus a freeform
custom tool that runs Python.

Strict mode requires additionalProperties: false and every property listed in
required; optional arguments are expressed as nullable types.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import operator
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from minx import memory
from minx.tools import jobs, news

# the child program _calc runs: evaluate argv[1] and print it, nothing else
_CALC_CHILD = (
    "import sys; from minx.tools.builtin_tools import evaluate_expression; "
    "print(evaluate_expression(sys.argv[1]), end='')"
)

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
        "description": "Read a UTF-8 text file from the user's machine, optionally a line range.",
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
        "description": "List directory entries, marking subdirectories with a trailing slash.",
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
        "name": "check_job",
        "description": (
            "Status and output of a background shell job (created when the user "
            "answered a shell approval with 'b'). Returns whether it is still "
            "running, its exit code, and the log."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "job_id": {"type": "integer", "description": "The job number."},
                "max_output_length": {
                    "type": ["integer", "null"],
                    "description": "Return only the last N characters of the log; null returns all of it.",
                },
            },
            "required": ["job_id", "max_output_length"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "calc",
        "description": "Evaluate an arithmetic expression exactly (+ - * / // % ** and parentheses).",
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
        "It runs in the output folder, so relative paths land there. "
        "The user must approve every run, and runs it to completion; they can "
        "interrupt it themselves. Use the shell tool for work you want backgrounded."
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


def _get_local_time(args: dict) -> str:
    tz = args.get("timezone")
    now = dt.datetime.now(ZoneInfo(tz)) if tz else dt.datetime.now().astimezone()
    return now.strftime("%Y-%m-%d %H:%M:%S %Z (%z)")


def _read_file(args: dict) -> str:
    text = resolve_path(args["path"]).read_text(encoding="utf-8")
    start, end = args.get("start_line"), args.get("end_line")
    if start is None and end is None:
        return text
    lines = text.splitlines(keepends=True)
    # Clamp to the 1-based contract: a zero or negative bound must not index
    # from the end of the file the way a bare Python slice would.
    lo = max(1, start) - 1 if start is not None else 0
    hi = end if end is not None and end >= 0 else len(lines)
    return "".join(lines[lo:hi])


def _list_dir(args: dict) -> str:
    entries = sorted(resolve_path(args["path"]).iterdir())
    return "\n".join(e.name + ("/" if e.is_dir() else "") for e in entries) or "(empty)"


_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_node(node: ast.AST):
    # bool is an int subclass; exclude it so True/False are not smuggled in as
    # numbers past the arithmetic-only contract.
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        return _BIN_OPS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    raise ValueError(f"unsupported syntax: {type(node).__name__}")


def evaluate_expression(expression: str) -> str:
    """Pure arithmetic evaluation; exposed for the calc subprocess runner."""
    return repr(_eval_node(ast.parse(expression, mode="eval").body))


def _calc(args: dict) -> str:
    # a subprocess keeps Ctrl+C reachable: an unbreakable in-process pow() would
    # freeze the REPL. The interrupt is the bound, not a guessed deadline.
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _CALC_CHILD, args["expression"]],
            capture_output=True,
            text=True,
            check=False,  # the caller reports the exit code to the model
        )
    except (OSError, ValueError) as exc:
        # the expression rides argv: an oversized one or an embedded NUL fails
        # at spawn, before the evaluator ever sees it
        return f"error: expression could not be run: {type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()
        return f"error: {detail[-1] if detail else 'evaluation failed'}"
    return proc.stdout


def _check_job(args: dict) -> str:
    job = jobs.get(args["job_id"])
    if job is None:
        return f"error: no job {args['job_id']}"
    log = jobs.read_log(job)
    cap = args.get("max_output_length")  # the model's own bound, the only one there is
    note = ""
    if cap is not None:
        if cap <= 0:  # cap 0 means none, not log[-0:]==all
            note = f"\n[max_output_length={cap} suppressed {len(log):,} characters]"
            log = ""
        elif len(log) > cap:
            note = f"\n[showing the last {cap:,} of {len(log):,} characters]"
            log = log[-cap:]
    body = log or ("" if note else "(no output yet)")
    return (
        f"job {job.id}: {jobs.describe(job)}\n"
        f"commands: {'; '.join(job.commands)}\n"
        f"output:{note}\n{body}"
    )


_MODULE_TOOLS = (news,)

_HANDLERS = {
    "get_local_time": _get_local_time,
    "read_file": _read_file,
    "list_dir": _list_dir,
    "calc": _calc,
    "check_job": _check_job,
}
_HANDLERS.update(memory.HANDLERS)
_HANDLERS.update({mod.TOOL["name"]: mod.run for mod in _MODULE_TOOLS})

EPHEMERAL_TOOLS = frozenset(
    mod.TOOL["name"] for mod in _MODULE_TOOLS if getattr(mod, "EPHEMERAL", False)
)


def call_function(name: str, arguments: str) -> str:
    """Runs one function call; errors return as strings the model can react to."""
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        return f"error: arguments were not valid JSON: {exc}"
    handler = _HANDLERS.get(name)
    if handler is None:
        return f"error: unknown function {name!r}"
    try:
        return handler(args)
    except Exception as exc:
        return f"error: {type(exc).__name__}: {exc}"


def run_python(code: str) -> str:
    """Executes the custom tool's Python payload; approval happens in executors.

    It runs to completion: the user approved this exact script, so cutting it
    off at some span would only ever kill work they asked for. Ctrl+C reaches
    the child through subprocess.run and ends it.
    """
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=False,
            cwd=workdir(),  # whatever the script writes lands in the output folder
        )
    except (OSError, ValueError) as exc:
        return f"error: the script could not be run: {type(exc).__name__}: {exc}"
    parts = [f"exit_code: {proc.returncode}"]
    if proc.stdout:
        parts.append(f"stdout:\n{proc.stdout}")
    if proc.stderr:
        parts.append(f"stderr:\n{proc.stderr}")
    return "\n".join(parts)
