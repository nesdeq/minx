"""Local work execution: every output item the client must answer, executed
uniformly and returned as input items for the next request.

Side-effectful items (python, shell, apply_patch, MCP calls) are gated on user
approval; declines are reported back to the model so it can adapt.
"""

from __future__ import annotations

import array
import codecs
import datetime as dt
import fcntl
import io
import json
import os
import selectors
import signal
import stat
import subprocess
import tempfile
import termios
import threading
import time
from pathlib import Path

from minx import ui
from minx.settings import Settings
from minx.tools import apply_patch, builtin_tools, jobs, usertools

LOCAL_TYPES = (
    "function_call",
    "custom_tool_call",
    "shell_call",
    "apply_patch_call",
    "mcp_approval_request",
)

_INTERRUPT_NOTE = "interrupted by the user before this call could run"

# 128 + SIGINT, the shell's convention for a process killed by an interrupt
_SIGINT_EXIT = 128 + int(signal.SIGINT)

# what open() asks the kernel for when creating a file, before the umask applies
_OPEN_CREATION_MODE = (
    stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH
)

# every permission bit and no elevation bit
_PERMISSION_BITS = stat.S_IRWXU | stat.S_IRWXG | stat.S_IRWXO


def collect_work(response) -> list:
    return [item for item in response.output if item.type in LOCAL_TYPES]


def _with_caller(output: dict, item) -> dict:
    """Echoes a call's execution context onto its output, unchanged.

    A call the hosted programmatic runtime made carries `caller` naming the
    program that produced it; the program only resumes when that comes back
    verbatim. Absent on ordinary direct calls, where nothing is added.
    """
    caller = getattr(item, "caller", None)
    if caller is None:
        return output
    if hasattr(caller, "model_dump"):
        caller = caller.model_dump(mode="json", exclude_none=True, warnings=False)
    output["caller"] = caller
    return output


def _stub_caller(stub: dict, item: dict) -> dict:
    """Same echo for an interrupt stub, whose source item is already a dict."""
    caller = item.get("caller")
    if caller is not None:
        stub["caller"] = caller
    return stub


def interrupted_outputs(items: list[dict]) -> list[dict]:
    """Synthesized outputs answering every tool call left dangling by an
    aborted turn; a thread carrying an unanswered call is rejected by the
    API on the next request."""
    # pair by type too: a call_id shared across kinds must not cross-answer
    answered = {
        (str(i["type"])[: -len("_output")], i.get("call_id"))
        for i in items
        if isinstance(i, dict) and str(i.get("type") or "").endswith("_output")
    }
    approved = {
        i.get("approval_request_id")
        for i in items
        if isinstance(i, dict) and i.get("type") == "mcp_approval_response"
    }
    stubs: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        itype = item.get("type")
        call_id = str(item.get("call_id") or "")
        if not call_id and itype in (
            "function_call", "custom_tool_call", "shell_call", "apply_patch_call"
        ):
            continue  # nothing to answer: an output must name the call it pairs with
        if itype in ("function_call", "custom_tool_call") and (itype, call_id) not in answered:
            stubs.append(
                _stub_caller(
                    {"type": f"{itype}_output", "call_id": call_id, "output": _INTERRUPT_NOTE},
                    item,
                )
            )
        elif itype == "shell_call" and (itype, call_id) not in answered:
            stubs.append(
                _stub_caller(
                    {
                        "type": "shell_call_output",
                        "call_id": call_id,
                        "output": [
                            {
                                "stdout": "",
                                "stderr": _INTERRUPT_NOTE,
                                "outcome": {"type": "exit", "exit_code": _SIGINT_EXIT},
                            }
                        ],
                    },
                    item,
                )
            )
        elif itype == "apply_patch_call" and (itype, call_id) not in answered:
            stubs.append(_stub_caller(_patch_output(call_id, "failed", _INTERRUPT_NOTE), item))
        elif itype == "mcp_approval_request" and item.get("id") is not None and item.get("id") not in approved:
            stubs.append(
                {
                    "type": "mcp_approval_response",
                    "approval_request_id": item["id"],
                    "approve": False,
                    "reason": _INTERRUPT_NOTE,
                }
            )
    return stubs


def ephemeral_call_ids(work: list) -> set[str]:
    return {
        item.call_id
        for item in work
        if item.type == "function_call" and item.name in builtin_tools.EPHEMERAL_TOOLS
    }


def execute_all(work: list, settings: Settings) -> list[dict]:
    return [_execute(item, settings) for item in work]


def _execute(item, settings: Settings) -> dict:
    if item.type == "function_call":
        return _with_caller(_function_call(item), item)
    if item.type == "custom_tool_call":
        return _with_caller(_custom_tool_call(item, settings), item)
    if item.type == "shell_call":
        return _with_caller(_shell_call(item, settings), item)
    if item.type == "apply_patch_call":
        return _with_caller(_apply_patch_call(item, settings), item)
    if item.type == "mcp_approval_request":
        return _mcp_approval(item, settings)
    raise ValueError(f"no executor for item type {item.type!r}")


def _function_call(item) -> dict:
    ui.status(_call_label(item))
    if usertools.handles(item.name):
        output = usertools.dispatch(item.name, item.arguments)
    else:
        output = builtin_tools.call_function(item.name, item.arguments)
        if item.name == "search_memory":
            # a failure must never display as an empty archive
            if output.startswith("error:"):
                ui.warn(f"memory search failed: {output.removeprefix('error:').strip()}")
            elif output.startswith(("no matching", "no memories")):
                ui.status("memory: 0 hit(s)")
            else:
                ui.status(f"memory: {len(output.splitlines())} hit(s)")
        elif item.name == "save_memory":
            if output.startswith("error:"):
                ui.warn(f"memory save failed: {output.removeprefix('error:').strip()}")
            else:
                ui.status(f"memory: {output}")
    return {"type": "function_call_output", "call_id": item.call_id, "output": output}


def _call_label(item) -> str:
    """Human-readable status line; memory tools get friendlier phrasing."""
    try:
        args = json.loads(item.arguments or "{}")
    except json.JSONDecodeError:
        args = {}
    if item.name == "save_memory" and "content" in args:
        target = "core memory" if args.get("core") else "memory"
        label = f"{target} ← {args['content']}"
        if args.get("replaces"):
            label += f" (replaces: {args['replaces']})"
        return label
    if item.name == "search_memory" and "query" in args:
        return f"memory ? {args['query']}"
    if item.name == "fetch_news" and args.get("categories"):
        return f"fetching feeds: {', '.join(args['categories'])}"
    if item.name == "create_tool" and "name" in args:
        return f"tool creation requested: {args['name']}"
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
    decision = ui.confirm_shell(
        f"run {len(commands)} shell command(s)?", settings.yes, settings.auto
    )

    entries: list[dict] = []
    if decision == "no":
        # exit 1, the conventional generic failure; the message says why
        entries.append(
            {
                "stdout": "",
                "stderr": "user declined execution",
                "outcome": {"type": "exit", "exit_code": 1},
            }
        )
    elif decision == "background":
        job = jobs.start(commands, settings.out_dir)
        ui.status(f"job {job.id} started in background (log: {job.log_path})")
        note = (
            f"user backgrounded these commands as job {job.id}; they run "
            "sequentially, detached, with all output in a log. Call check_job "
            f"with job_id={job.id} for status and output; do not assume they "
            "finished."
        )
        entries = [
            {
                "stdout": note if i == 0 else "",
                "stderr": "",
                "outcome": {"type": "exit", "exit_code": 0},
            }
            for i in range(len(commands))
        ]
    else:
        # timeout_ms is a real bound at 0, not "unset": only None means no deadline
        budget = (
            dt.timedelta(milliseconds=timeout_ms).total_seconds()
            if timeout_ms is not None
            else None
        )
        deadline = time.monotonic() + budget if budget is not None else None
        interrupted = False
        settings.out_dir.mkdir(parents=True, exist_ok=True)  # the commands run in it
        for cmd in commands:
            if interrupted:
                entries.append(
                    {
                        "stdout": "",
                        "stderr": "skipped: an earlier command was interrupted by the user",
                        "outcome": {"type": "exit", "exit_code": 1},
                    }
                )
                continue
            remaining = deadline - time.monotonic() if deadline else None
            if remaining is not None and remaining <= 0:
                entries.append({"stdout": "", "stderr": "", "outcome": {"type": "timeout"}})
                continue
            # the API defines max_output_length per command, not as a shared pool
            stdout, stderr, outcome, interrupted = _run_live(
                cmd, remaining, max_len, settings.out_dir
            )
            stdout, stderr = _truncate_pair(stdout, stderr, max_len)
            entries.append({"stdout": stdout, "stderr": stderr, "outcome": outcome})

    result: dict = {"type": "shell_call_output", "call_id": item.call_id, "output": entries}
    if max_len is not None:
        result["max_output_length"] = max_len
    return result


class _Stream:
    """One of a command's pipes: teed to the terminal live, captured for the model.

    Reads are non-blocking, so nothing here can wait on an end-of-file that a
    surviving grandchild is holding open. What bounds the captured copy is the
    model's own max_output_length; when it sets none it wants everything, and
    inventing a ceiling here would silently withhold output it asked for.
    """

    def __init__(self, pipe, capture_limit: int | None) -> None:
        self._pipe = pipe
        self.fd = pipe.fileno()
        os.set_blocking(self.fd, False)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._parts: list[str] = []
        self._captured = 0
        self._limit = capture_limit

    def buffered(self) -> int:
        """Bytes the kernel is holding for this pipe right now."""
        count = array.array("i", [0])
        try:
            fcntl.ioctl(self.fd, termios.FIONREAD, count)
        except OSError:
            return 0
        return count[0]

    def read_available(self, limit: int | None = None) -> int:
        """Consumes up to limit buffered bytes (all of them when None); returns
        how many were read. Never blocks, so it cannot hang on an open pipe."""
        want = self.buffered() if limit is None else limit
        read = 0
        while read < want:
            try:
                chunk = os.read(self.fd, min(want - read, io.DEFAULT_BUFFER_SIZE))
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            read += len(chunk)
            self._absorb(self._decoder.decode(chunk))
        return read

    def _absorb(self, text: str) -> None:
        if not text:
            return
        ui.write_dim(text)  # the tee is always whole; only the captured copy is bounded
        if self._limit is None:
            self._parts.append(text)
            return
        if self._captured >= self._limit:
            return
        room = self._limit - self._captured
        self._parts.append(text[:room])
        self._captured += min(len(text), room)
        if self._captured >= self._limit:
            self._parts.append(
                f"\n[max_output_length reached at {self._limit:,} characters;"
                " the terminal saw the rest]\n"
            )

    def note(self, text: str) -> None:
        self._parts.append(text)

    def close(self) -> None:
        self._pipe.close()

    def finish(self) -> str:
        self._absorb(self._decoder.decode(b"", final=True))
        return "".join(self._parts)


def _run_live(
    cmd: str,
    timeout_s: float | None,
    capture_limit: int | None = None,
    cwd: Path | None = None,
) -> tuple[str, str, dict, bool]:
    """Runs one command in cwd, teeing output to the terminal while capturing it.

    Reading is driven by the command's lifetime, never by end-of-pipe. A
    grandchild that inherits the pipe (`cmd &`, or a setsid escape the
    process-group kill cannot reach) holds it open after the command exits, so
    waiting for EOF waits for an event that will not come. Instead the loop
    selects on both pipes plus a descriptor that becomes readable exactly when
    wait() returns, then consumes the bytes the kernel still holds and stops:
    whatever a survivor writes afterwards is not this command's output.

    Ctrl+C kills this command only (returned as interrupted=True); the turn
    survives and the model sees the partial output plus an interrupt note.
    """
    proc = subprocess.Popen(
        cmd,
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,  # its own process group, so _kill reaps children too
        cwd=cwd,
    )
    out = _Stream(proc.stdout, capture_limit)
    err = _Stream(proc.stderr, capture_limit)
    exited_r, exited_w = os.pipe()

    def _signal_exit() -> None:
        try:
            proc.wait()
            os.write(exited_w, b"\0")
        except OSError:
            pass
        finally:
            os.close(exited_w)

    threading.Thread(target=_signal_exit, daemon=True).start()

    selector = selectors.DefaultSelector()
    selector.register(out.fd, selectors.EVENT_READ, out)
    selector.register(err.fd, selectors.EVENT_READ, err)
    selector.register(exited_r, selectors.EVENT_READ, None)

    interrupted = False
    deadline = time.monotonic() + timeout_s if timeout_s is not None else None
    try:
        while True:
            wait = None if deadline is None else max(0.0, deadline - time.monotonic())
            ready = selector.select(wait)
            if not ready:  # reachable only with a deadline, and only once it passed
                _kill(proc)
                outcome: dict = {"type": "timeout"}
                break
            for key, _ in ready:
                if key.data is not None:
                    key.data.read_available(io.DEFAULT_BUFFER_SIZE)
            if any(key.data is None for key, _ in ready):
                outcome = {"type": "exit", "exit_code": proc.returncode}
                break
    except KeyboardInterrupt:
        _kill(proc)
        interrupted = True
        err.note("[interrupted by user]\n")
        outcome = {"type": "exit", "exit_code": _SIGINT_EXIT}
    finally:
        selector.close()
        out.read_available()  # exactly what the command left behind, then stop
        err.read_available()
        os.close(exited_r)
        out.close()
        err.close()
    ui.ensure_line_start()
    return out.finish(), err.finish(), outcome, interrupted


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def _truncate_pair(stdout: str, stderr: str, max_len: int | None) -> tuple[str, str]:
    """Caps combined stdout+stderr at the remaining budget, stdout first."""
    if max_len is None or len(stdout) + len(stderr) <= max_len:
        return stdout, stderr
    max_len = max(0, max_len)  # a negative budget must truncate, never end-slice
    stdout = stdout[:max_len]
    return stdout, stderr[: max_len - len(stdout)]


def _write_atomic(path: Path, text: str) -> None:
    """Same-directory temp file plus rename: a crash mid-write never truncates
    the target; an update keeps its mode, a create gets open()'s default."""
    try:
        # rwx for the three classes and nothing else: S_IMODE would keep
        # setuid/setgid/sticky across a rewrite by model-authored text
        mode = path.stat().st_mode & _PERMISSION_BITS
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = _OPEN_CREATION_MODE & ~umask
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _apply_patch_call(item, settings: Settings) -> dict:
    op = item.operation
    path = Path(op.path).expanduser()
    if not path.is_absolute():
        path = settings.out_dir / path  # generated files land in the output folder
    title = f"apply_patch {op.type} {op.path}"
    ui.show_block(getattr(op, "diff", "") or "(no diff: delete)", title)

    if not ui.confirm(f"{op.type} {op.path}?", settings.yes):
        return _patch_output(item.call_id, "failed", "user declined the patch")
    try:
        if op.type == "create_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(path, apply_patch.apply_create(op.diff))
        elif op.type == "update_file":
            original = path.read_text(encoding="utf-8")
            _write_atomic(path, apply_patch.apply_update(original, op.diff))
        elif op.type == "delete_file":
            path.unlink()
        else:
            return _patch_output(item.call_id, "failed", f"unknown operation {op.type!r}")
    except (OSError, ValueError, apply_patch.PatchError) as exc:
        # ValueError covers UnicodeDecodeError: a non-UTF-8 target is a failed
        # patch, not a crash the model reads as an interrupt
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
