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
from minx.tools import jobs
from minx.tools import news

CALC_TIMEOUT_SECONDS = 10.0  # user-approved 2026-07-06; bounds runaway arithmetic

# User-approved 2026-07-11: bounds a hung script or user tool. Output is
# captured, not teed, so a stall is invisible until the call returns;
# long-running work belongs in the shell tool, whose output streams live.
# Ctrl+C still aborts sooner. Shared by run_python and usertools.run.
PYTHON_TIMEOUT_SECONDS = 180.0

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
                "path": {"type": "string", "description": "Absolute or cwd-relative path."},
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
                "path": {"type": "string", "description": "Absolute or cwd-relative path."},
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

# Advertised only when settings.memory is not "off" (toolkit gates them).
MEMORY_TOOL_DEFINITIONS: list[dict] = [
    {
        "type": "function",
        "name": "search_memory",
        "description": (
            "Search the user's persistent memory archive for facts from past "
            "sessions. Results carry timestamps; on conflicts prefer recent entries."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for."},
                "max_results": {
                    "type": ["integer", "null"],
                    "description": "Cap on results; null uses the backend default.",
                },
            },
            "required": ["query", "max_results"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "save_memory",
        "description": (
            "Persist a fact about the user to long-term memory. Use when the user "
            "shares durable information or asks you to remember something. Set "
            "core=true only for identity-level facts that belong in every future "
            "session (name, role, standing preferences)."
        ),
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "The fact, stated plainly and self-contained.",
                },
                "core": {
                    "type": "boolean",
                    "description": "Promote into the always-loaded digest.",
                },
            },
            "required": ["content", "core"],
            "additionalProperties": False,
        },
    },
]

# Advertised only when the "news" tool group is enabled (toolkit gates it).
NEWS_TOOL_DEFINITION: dict = {
    "type": "function",
    "name": "fetch_news",
    "description": (
        "Fetch current stories from curated RSS feeds; always returns every "
        "story from every feed. Categories: news (tech, science, culture), "
        "games (gaming press), finance (markets, business). Triggered by the "
        "user's !news, !games, and !finance bang commands; combine categories "
        "in one call."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "categories": {
                "type": "array",
                "items": {"type": "string", "enum": ["news", "games", "finance"]},
                "description": "Feed categories to fetch, at least one.",
            },
        },
        "required": ["categories"],
        "additionalProperties": False,
    },
}

# Freeform custom tool: input arrives as raw text, not JSON.
PYTHON_TOOL_DEFINITION: dict = {
    "type": "custom",
    "name": "run_python",
    "description": (
        "Run a Python script on the user's machine and get back stdout, stderr and "
        "the exit code. Send raw Python source as the tool input, no markdown fences. "
        "The user must approve every run. Scripts are stopped after "
        f"{PYTHON_TIMEOUT_SECONDS:g}s; use the shell tool for long-running work."
    ),
}


def _get_local_time(args: dict) -> str:
    tz = args.get("timezone")
    now = dt.datetime.now(ZoneInfo(tz)) if tz else dt.datetime.now().astimezone()
    return now.strftime("%Y-%m-%d %H:%M:%S %Z (%z)")


def _read_file(args: dict) -> str:
    text = Path(args["path"]).expanduser().read_text(encoding="utf-8")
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
    entries = sorted(Path(args["path"]).expanduser().iterdir())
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
    # A subprocess isolates the arithmetic: Ctrl+C or the timeout kills the
    # child instead of freezing the REPL inside an unbreakable pow().
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from minx.tools.builtin_tools import evaluate_expression; "
                "print(evaluate_expression(sys.argv[1]), end='')",
                args["expression"],
            ],
            capture_output=True,
            text=True,
            timeout=CALC_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return f"error: calculation exceeded {CALC_TIMEOUT_SECONDS:g}s and was stopped"
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()
        return f"error: {detail[-1] if detail else 'evaluation failed'}"
    return proc.stdout


def _check_job(args: dict) -> str:
    job = jobs.get(args["job_id"])
    if job is None:
        return f"error: no job {args['job_id']}"
    log = jobs.read_log(job)
    cap = args.get("max_output_length")
    if cap is not None:
        log = log[-cap:] if cap > 0 else ""  # cap 0 means none, not log[-0:]==all
    return (
        f"job {job.id}: {jobs.describe(job)}\n"
        f"commands: {'; '.join(job.commands)}\n"
        f"output:\n{log or '(no output yet)'}"
    )


def _fetch_news(args: dict) -> str:
    return news.fetch_news(args["categories"])


def _search_memory(args: dict) -> str:
    return memory.tool_search(args["query"], args.get("max_results"))


def _save_memory(args: dict) -> str:
    return memory.tool_save(args["content"], bool(args.get("core")))


_HANDLERS = {
    "get_local_time": _get_local_time,
    "read_file": _read_file,
    "list_dir": _list_dir,
    "calc": _calc,
    "check_job": _check_job,
    "fetch_news": _fetch_news,
    "search_memory": _search_memory,
    "save_memory": _save_memory,
}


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
    """Executes the custom tool's Python payload; approval happens in executors."""
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=PYTHON_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return (
            f"error: the script exceeded {PYTHON_TIMEOUT_SECONDS:g}s and was stopped; "
            "run long work through the shell tool instead"
        )
    parts = [f"exit_code: {proc.returncode}"]
    if proc.stdout:
        parts.append(f"stdout:\n{proc.stdout}")
    if proc.stderr:
        parts.append(f"stderr:\n{proc.stderr}")
    return "\n".join(parts)
