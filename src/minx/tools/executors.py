"""Local work execution: every output item the client must answer, executed
uniformly and returned as input items for the next request.

Side-effectful items (python, shell, apply_patch, MCP calls) are gated on user
approval; declines are reported back to the model so it can adapt.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from minx.tools import apply_patch
from minx.tools import builtin_tools
from minx import ui
from minx.tools import usertools
from minx.settings import Settings

LOCAL_TYPES = (
    "function_call",
    "custom_tool_call",
    "shell_call",
    "apply_patch_call",
    "mcp_approval_request",
)


def collect_work(response) -> list:
    return [item for item in response.output if item.type in LOCAL_TYPES]


def execute_all(work: list, settings: Settings) -> list[dict]:
    return [_execute(item, settings) for item in work]


def _execute(item, settings: Settings) -> dict:
    if item.type == "function_call":
        return _function_call(item)
    if item.type == "custom_tool_call":
        return _custom_tool_call(item, settings)
    if item.type == "shell_call":
        return _shell_call(item, settings)
    if item.type == "apply_patch_call":
        return _apply_patch_call(item, settings)
    if item.type == "mcp_approval_request":
        return _mcp_approval(item, settings)
    raise ValueError(f"no executor for item type {item.type!r}")


def _function_call(item) -> dict:
    if item.name == "create_tool":
        ui.status("tool creation requested")
        output = usertools.handle_create(item.arguments)
    elif usertools.exists(item.name):
        ui.status(_call_label(item))
        output = usertools.run(item.name, item.arguments)
    else:
        ui.status(_call_label(item))
        output = builtin_tools.call_function(item.name, item.arguments)
        if item.name == "search_memory":
            hits = 0 if output.startswith(("no matching", "error:")) else len(output.splitlines())
            ui.status(f"memory: {hits} hit(s)")
    return {"type": "function_call_output", "call_id": item.call_id, "output": output}


def _call_label(item) -> str:
    """Human-readable status line; memory tools get friendlier phrasing."""
    try:
        args = json.loads(item.arguments or "{}")
    except json.JSONDecodeError:
        args = {}
    if item.name == "save_memory" and "content" in args:
        target = "core memory" if args.get("core") else "memory"
        return f"{target} ← {args['content']}"
    if item.name == "search_memory" and "query" in args:
        return f"memory ? {args['query']}"
    return f"{item.name}({item.arguments})"


def _custom_tool_call(item, settings: Settings) -> dict:
    if item.name == "run_python":
        ui.show_block(item.input, "python")
        if ui.confirm("run this Python script?", settings.yes):
            output = builtin_tools.run_python(item.input)
        else:
            output = "user declined to run this script"
    else:
        output = f"error: unknown custom tool {item.name!r}"
    return {"type": "custom_tool_call_output", "call_id": item.call_id, "output": output}


def _shell_call(item, settings: Settings) -> dict:
    action = item.action
    commands: list[str] = list(action.commands)
    timeout_ms = getattr(action, "timeout_ms", None)
    max_len = getattr(action, "max_output_length", None)

    ui.show_block("\n".join(commands), "shell")
    approved = ui.confirm(f"run {len(commands)} shell command(s)?", settings.yes)

    entries: list[dict] = []
    if not approved:
        # exit code 1 is the conventional generic failure; the message tells
        # the model why nothing ran.
        entries.append(
            {
                "stdout": "",
                "stderr": "user declined execution",
                "outcome": {"type": "exit", "exit_code": 1},
            }
        )
    else:
        deadline = time.monotonic() + timeout_ms / 1000 if timeout_ms else None
        remaining_cap = max_len  # combined stdout+stderr budget for the whole call
        for cmd in commands:
            remaining = deadline - time.monotonic() if deadline else None
            if remaining is not None and remaining <= 0:
                entries.append({"stdout": "", "stderr": "", "outcome": {"type": "timeout"}})
                continue
            try:
                proc = subprocess.run(
                    cmd, shell=True, capture_output=True, text=True, timeout=remaining
                )
                stdout, stderr = proc.stdout, proc.stderr
                outcome: dict = {"type": "exit", "exit_code": proc.returncode}
            except subprocess.TimeoutExpired as exc:
                stdout = _as_text(exc.stdout)
                stderr = _as_text(exc.stderr)
                outcome = {"type": "timeout"}
            stdout, stderr = _truncate_pair(stdout, stderr, remaining_cap)
            if remaining_cap is not None:
                remaining_cap -= len(stdout) + len(stderr)
            entries.append({"stdout": stdout, "stderr": stderr, "outcome": outcome})

    result: dict = {"type": "shell_call_output", "call_id": item.call_id, "output": entries}
    if max_len is not None:
        result["max_output_length"] = max_len
    return result


def _as_text(data) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _truncate_pair(stdout: str, stderr: str, max_len: int | None) -> tuple[str, str]:
    """Caps combined stdout+stderr at the remaining budget, stdout first."""
    if max_len is None or len(stdout) + len(stderr) <= max_len:
        return stdout, stderr
    stdout = stdout[:max_len]
    return stdout, stderr[: max_len - len(stdout)]


def _apply_patch_call(item, settings: Settings) -> dict:
    op = item.operation
    path = Path(op.path)
    title = f"apply_patch {op.type} {op.path}"
    ui.show_block(getattr(op, "diff", "") or "(no diff: delete)", title)

    if not ui.confirm(f"{op.type} {op.path}?", settings.yes):
        return _patch_output(item.call_id, "failed", "user declined the patch")
    try:
        if op.type == "create_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(apply_patch.apply_create(op.diff), encoding="utf-8")
        elif op.type == "update_file":
            original = path.read_text(encoding="utf-8")
            path.write_text(apply_patch.apply_update(original, op.diff), encoding="utf-8")
        elif op.type == "delete_file":
            path.unlink()
        else:
            return _patch_output(item.call_id, "failed", f"unknown operation {op.type!r}")
    except (OSError, apply_patch.PatchError) as exc:
        return _patch_output(item.call_id, "failed", f"{type(exc).__name__}: {exc}")
    ui.status(f"{op.type} applied to {op.path}")
    return _patch_output(item.call_id, "completed", f"{op.type} applied to {op.path}")


def _patch_output(call_id: str, status: str, output: str) -> dict:
    return {
        "type": "apply_patch_call_output",
        "call_id": call_id,
        "status": status,
        "output": output,
    }


def _mcp_approval(item, settings: Settings) -> dict:
    try:
        args = json.dumps(json.loads(item.arguments), indent=2)
    except (json.JSONDecodeError, TypeError):
        args = str(item.arguments)
    ui.show_block(args, f"MCP {item.server_label} -> {item.name}")
    approve = ui.confirm(f"allow MCP tool {item.name!r} on {item.server_label!r}?", settings.yes)
    response: dict = {
        "type": "mcp_approval_response",
        "approval_request_id": item.id,
        "approve": approve,
    }
    if not approve:
        response["reason"] = "declined by user"
    return response
