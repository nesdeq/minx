"""Local work execution: every item the client answers, gated where it touches the machine, returned as input items."""

from __future__ import annotations

import array
import codecs
import fcntl
import io
import json
import os
import selectors
import signal
import stat
import subprocess
import termios
import threading
import time
from pathlib import Path

from minx import memory, ui
from minx.controls import TermFilter, terminal_text
from minx.core import content
from minx.core.conversation import dump_item
from minx.settings import Settings
from minx.tools import apply_patch, builtin_tools, clienttools, jobs, usertools

# the call types answered by call_id; an MCP approval request is answered by its own id
_CALL_TYPES = ("function_call", "custom_tool_call", "shell_call", "apply_patch_call")
# every item the client answers, so each one executed is also one an aborted turn stubs
LOCAL_TYPES = (*_CALL_TYPES, "mcp_approval_request")

_INTERRUPT_NOTE = "interrupted by the user before this call finished"
# what the model reads in place of an output the API refused, as unreadable or as too much
WITHHELD = "error: the API could not take this tool's output, so it was withheld"

# 128 + SIGINT, the shell's convention for a process killed by an interrupt; the bridge exits with it too
SIGINT_EXIT = 128 + int(signal.SIGINT)
# the conventional generic failure, for a command that never ran: declined, skipped, or its executor raised
_FAILURE_EXIT = 1

# epoll, which waits for a command on Linux, takes its timeout as a C int of milliseconds
_LONGEST_WAIT_MS = 2**31 - 1

# every permission bit and no elevation bit
_PERMISSION_BITS = stat.S_IRWXU | stat.S_IRWXG | stat.S_IRWXO

# read once at import, before any thread exists: the umask is read only by setting it, which a file another thread creates meanwhile would miss
_UMASK = os.umask(0)
os.umask(_UMASK)


def collect_work(response) -> list:
    return [item for item in response.output if item.type in LOCAL_TYPES]


def _with_caller(output: dict, item) -> dict:
    """Echoes a program-made call's caller onto its output verbatim, which the program needs to resume; direct calls get none."""
    caller = getattr(item, "caller", None)
    if caller is None:
        return output
    if hasattr(caller, "model_dump"):
        caller = dump_item(caller)  # resent, so dumped as every resent item is
    output["caller"] = caller
    return output


def _stub_caller(stub: dict, item: dict) -> dict:
    """Same echo for an interrupt stub, whose source item is already a dict."""
    caller = item.get("caller")
    if caller is not None:
        stub["caller"] = caller
    return stub


def interrupted_outputs(items: list[dict]) -> list[dict]:
    """Stub outputs for every call an aborted turn left dangling, which the API would reject on the next request."""
    # pair by type too: a call_id shared across kinds must not cross-answer
    answered = {
        (str(i["type"])[: -len("_output")], i.get("call_id"))
        for i in items
        if str(i.get("type") or "").endswith("_output")
    }
    approved = {i.get("approval_request_id") for i in items if i.get("type") == "mcp_approval_response"}
    stubs: list[dict] = []
    for item in items:
        itype = item.get("type")
        if itype == "mcp_approval_request":
            if item.get("id") is not None and item.get("id") not in approved:
                stubs.append(_answer(itype, item["id"], _INTERRUPT_NOTE, SIGINT_EXIT))
            continue
        call_id = str(item.get("call_id") or "")
        # a call with no id has nothing to answer: an output must name the call it pairs with
        if itype in _CALL_TYPES and call_id and (itype, call_id) not in answered:
            stubs.append(_stub_caller(_answer(itype, call_id, _INTERRUPT_NOTE, SIGINT_EXIT), item))
    return stubs


def withheld(item: dict) -> dict:
    """An item with WITHHELD for what its tool returned, how a command ended kept; an item holding no such output comes back as it is."""
    itype = item.get("type")
    if itype in ("function_call_output", "custom_tool_call_output"):
        return {**item, "output": WITHHELD}
    if itype == "shell_call_output":
        return {**item, "output": [{**entry, "stdout": WITHHELD, "stderr": ""} for entry in item["output"]]}
    return item


def without_last_outputs(items: list[dict]) -> list[dict]:
    """A history with what its last tool round returned withheld, every call still answered."""
    last_call = max((i for i, item in enumerate(items) if item.get("type") in _CALL_TYPES), default=-1)
    return [*items[: last_call + 1], *map(withheld, items[last_call + 1 :])]


def _answer(itype: str, ident: str, note: str, exit_code: int) -> dict:
    """The output answering a call of itype that produced none of its own; ident is the call id, or an MCP request's own id."""
    if itype == "shell_call":
        return {"type": "shell_call_output", "call_id": ident, "output": [_exited(note, exit_code)]}
    if itype == "apply_patch_call":
        return _patch_output(ident, "failed", note)
    if itype == "mcp_approval_request":
        return {"type": "mcp_approval_response", "approval_request_id": ident, "approve": False, "reason": note}
    return {"type": f"{itype}_output", "call_id": ident, "output": note}


def _exited(stderr: str, exit_code: int, stdout: str = "") -> dict:
    """One command's entry in a shell call's output, for a command that exited or never ran."""
    return {"stdout": stdout, "stderr": stderr, "outcome": {"type": "exit", "exit_code": exit_code}}


def _failed(item, note: str) -> dict:
    """The answer for a call whose executor raised."""
    if item.type == "mcp_approval_request":
        return _answer(item.type, item.id, note, _FAILURE_EXIT)
    return _with_caller(_answer(item.type, item.call_id, note, _FAILURE_EXIT), item)


def _standing_yes(settings: Settings) -> bool:
    """What answers a y/N gate unasked: --yes or auto; the shell gate and create_tool's read the flags their own way."""
    return settings.yes or settings.auto


def ephemeral_call_ids(work: list, settings: Settings) -> set[str]:
    return {
        item.call_id
        for item in work
        if item.type == "function_call"
        and (item.name in builtin_tools.EPHEMERAL_TOOLS or clienttools.flagged(settings, item.name, "ephemeral"))
    }


def execute_all(work: list, settings: Settings, done: list[dict]) -> None:
    """Answers the work in order into done, each output appended as it exists, so an interrupt keeps every finished one."""
    for item in work:
        try:
            output = _execute(item, settings)
        except Exception as exc:
            # errors are values: a crashed executor answers its own call and the rest still run
            ui.ensure_line_start()
            ui.warn(f"{item.type} failed: {type(exc).__name__}: {exc}")
            output = _failed(item, f"error: {type(exc).__name__}: {exc}")
        done.append(content.encodable(output))


def _execute(item, settings: Settings) -> dict:
    if item.type == "function_call":
        return _with_caller(_function_call(item, settings), item)
    if item.type == "custom_tool_call":
        return _with_caller(_custom_tool_call(item, settings), item)
    if item.type == "shell_call":
        return _with_caller(_shell_call(item, settings), item)
    if item.type == "apply_patch_call":
        return _with_caller(_apply_patch_call(item, settings), item)
    if item.type == "mcp_approval_request":
        return _mcp_approval(item, settings)
    raise ValueError(f"no executor for item type {item.type!r}")


def _function_call(item, settings: Settings) -> dict:
    ui.status(_call_label(item))
    question = builtin_tools.approval(item.name, item.arguments)
    output: str | list[dict]
    if question is not None and not ui.confirm(question, _standing_yes(settings)):
        output = f"user declined this {item.name} call"
    elif clienttools.find(settings, item.name) is not None:
        output = clienttools.dispatch(item.name, item.arguments)
    elif usertools.handles(item.name):
        output = usertools.dispatch(item.name, item.arguments, settings.auto)
    else:
        output = builtin_tools.call_function(item.name, item.arguments)
        if item.name == "search_memory":
            # a failure must never display as an empty archive
            if output.startswith("error:"):
                ui.warn(f"memory search failed: {output.removeprefix('error:').strip()}")
            elif output in (memory.NO_MATCHES, memory.NO_MEMORIES):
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
    """Human-readable status line; memory tools get friendlier phrasing, and arguments of any shape still label."""
    args = builtin_tools.parse_arguments(item.arguments)
    if isinstance(args, str):
        args = {}
    if item.name == "save_memory" and "content" in args:
        target = "core memory" if args.get("core") else "memory"
        label = f"{target} ← {args['content']}"
        if args.get("replaces"):
            label += f" (replaces: {args['replaces']})"
        return label
    if item.name == "search_memory" and "query" in args:
        return f"memory ? {args['query']}"
    if item.name == "fetch_news" and isinstance(args.get("categories"), list) and args["categories"]:
        return f"fetching feeds: {', '.join(map(str, args['categories']))}"
    if item.name == "create_tool" and "name" in args:
        return f"tool creation requested: {args['name']}"
    return f"{item.name}({item.arguments})"


def _custom_tool_call(item, settings: Settings) -> dict:
    if item.name == builtin_tools.PYTHON_TOOL_DEFINITION["name"]:
        code = builtin_tools.python_source(item.input)
        ui.show_block(code, "python")
        if ui.confirm("run this Python script?", _standing_yes(settings)):
            output = builtin_tools.run_python(code)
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

    result: dict = {"type": "shell_call_output", "call_id": item.call_id, "output": []}
    if max_len is not None:
        result["max_output_length"] = max_len
    if not commands:
        return result  # nothing to run, so nothing to approve, and an empty list answers it

    ui.show_block("\n".join(commands), "shell")
    decision = ui.confirm_shell(
        f"run {len(commands)} shell command(s)?", settings.yes, settings.auto
    )

    entries: list[dict] = result["output"]
    if decision == "no":
        entries.append(_exited("user declined execution", _FAILURE_EXIT))
    elif decision == "background":
        job = jobs.start(commands, settings.out_dir)
        ui.status(f"job {job.id} started in background (log: {job.log_path})")
        note = (
            f"these commands went to the background as job {job.id}; they run in "
            "order, each in its own shell, detached, with all output in a log. Call "
            f"{jobs.TOOL['name']} with job_id={job.id} for status and output; do not assume "
            "they finished."
        )
        entries.extend(_exited("", 0, note if i == 0 else "") for i in range(len(commands)))
    else:
        # timeout_ms is a real bound at 0, not "unset": no deadline is None, or one past the longest wait there is
        deadline = None
        if timeout_ms is not None and timeout_ms <= _LONGEST_WAIT_MS:
            deadline = time.monotonic() + timeout_ms / 1000
        interrupted = False
        settings.out_dir.mkdir(parents=True, exist_ok=True)  # the commands run in it
        for cmd in commands:
            if interrupted:
                entries.append(_exited("skipped: an earlier command was interrupted by the user", _FAILURE_EXIT))
                continue
            remaining = deadline - time.monotonic() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                entries.append({"stdout": "", "stderr": "", "outcome": {"type": "timeout"}})
                continue
            # the API defines max_output_length per command, not as a shared pool
            try:
                stdout, stderr, outcome, interrupted = _run_live(
                    cmd, remaining, max_len, settings.out_dir
                )
            except (OSError, ValueError) as exc:
                # answered in its place: an error for the whole call would hide what the commands before it did
                note = f"error: the command could not be run: {type(exc).__name__}: {exc}"
                entries.append(_exited(note, _FAILURE_EXIT))
                continue
            stdout, stderr = _truncate_pair(stdout, stderr, max_len)
            entries.append({"stdout": stdout, "stderr": stderr, "outcome": outcome})
    return result


class _Stream:
    """One pipe of a command, teed live through the escape filter and captured raw up to a limit, read non-blocking."""

    def __init__(self, pipe, capture_limit: int | None) -> None:
        self.fd = pipe.fileno()
        os.set_blocking(self.fd, False)
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        # an escape from the command could move the cursor or the scroll region and hide the next gate's body
        self._screen = TermFilter()
        self._parts: list[str] = []
        self._captured = 0
        self._limit = capture_limit
        self.eof = False  # a read met the end of the pipe, so it never has more to give

    def buffered(self) -> int:
        """Bytes the kernel is holding for this pipe right now."""
        count = array.array("i", [0])
        try:
            fcntl.ioctl(self.fd, termios.FIONREAD, count)
        except OSError:
            return 0
        return count[0]

    def read_available(self, limit: int | None = None) -> int:
        """Consumes up to limit buffered bytes (all when None) and returns how many, setting eof when a read meets the end of the pipe; never blocks on an open pipe."""
        want = self.buffered() if limit is None else limit
        read = 0
        while read < want:
            try:
                chunk = os.read(self.fd, min(want - read, io.DEFAULT_BUFFER_SIZE))
            except OSError:
                break
            if not chunk:
                self.eof = True
                break
            read += len(chunk)
            self._absorb(self._decoder.decode(chunk))
        return read

    def _absorb(self, text: str) -> None:
        if not text:
            return
        self._tee(self._screen.feed(text))  # the tee is always whole; only the captured copy is bounded
        if self._limit is None:
            self._parts.append(text)
            return
        room = self._limit - self._captured
        if room > 0:
            self._parts.append(text[:room])
            self._captured += min(len(text), room)

    @staticmethod
    def _tee(ops: list[tuple[str, str]]) -> None:
        shown = terminal_text(ops)
        if shown:
            ui.write_dim(shown)

    def note(self, text: str) -> None:
        self._parts.append(text)

    def finish(self) -> str:
        self._absorb(self._decoder.decode(b"", final=True))
        self._tee(self._screen.finish())
        return "".join(self._parts)


def _run_live(
    cmd: str,
    timeout_s: float | None,
    capture_limit: int | None = None,
    cwd: Path | None = None,
) -> tuple[str, str, dict, bool]:
    """Runs one command in cwd, teeing and capturing its output until it exits; Ctrl+C kills it alone and returns interrupted."""
    proc = subprocess.Popen(
        cmd,
        shell=True,
        stdin=subprocess.DEVNULL,  # the terminal's input is the user's; a command reading it would steal keystrokes
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,  # its own process group, so kill_group ends its children too
        cwd=cwd,
    )
    try:
        return _watch(proc, timeout_s, capture_limit)
    except BaseException:
        jobs.kill_group(proc)  # whatever broke the watch, the command does not outlive it
        raise
    finally:
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()


def _watch(
    proc: subprocess.Popen, timeout_s: float | None, capture_limit: int | None
) -> tuple[str, str, dict, bool]:
    """Tees and captures proc's output until it exits, its deadline passes, or Ctrl+C kills it."""
    # one past the model's bound, so a capture that was cut shows as overflow when _truncate_pair fits the pair
    limit = None if capture_limit is None else capture_limit + 1
    out = _Stream(proc.stdout, limit)
    err = _Stream(proc.stderr, limit)
    # readable once wait() returns: reads follow the command's exit, never EOF, which a grandchild holding the pipe withholds
    exited_r, exited_w = os.pipe()
    started = False
    selector = selectors.DefaultSelector()
    interrupted = False
    outcome: dict = {}
    try:

        def _signal_exit() -> None:
            try:
                proc.wait()
                os.write(exited_w, b"\0")
            except OSError:
                pass
            finally:
                os.close(exited_w)

        threading.Thread(target=_signal_exit, daemon=True).start()
        started = True
        selector.register(out.fd, selectors.EVENT_READ, out)
        selector.register(err.fd, selectors.EVENT_READ, err)
        selector.register(exited_r, selectors.EVENT_READ, None)
        deadline = time.monotonic() + timeout_s if timeout_s is not None else None
        try:
            while True:
                wait = None if deadline is None else max(0.0, deadline - time.monotonic())
                ready = selector.select(wait)
                for key, _ in ready:
                    if key.data is not None:
                        key.data.read_available(io.DEFAULT_BUFFER_SIZE)
                        if key.data.eof:
                            selector.unregister(key.fileobj)  # a pipe at its end reads ready forever; the exit pipe alone ends the loop
                if any(key.data is None for key, _ in ready):
                    outcome = {"type": "exit", "exit_code": jobs.shell_status(proc.wait())}
                    break
                # checked every pass, not only on a quiet one: a command that never stops printing still meets its deadline
                if deadline is not None and time.monotonic() >= deadline:
                    jobs.kill_group(proc)
                    outcome = {"type": "timeout"}
                    break
        except KeyboardInterrupt:
            jobs.kill_group(proc)
            interrupted = True
            err.note("[interrupted by user]\n")
            outcome = {"type": "exit", "exit_code": SIGINT_EXIT}
    finally:
        if not started:
            os.close(exited_w)
        selector.close()
        out.read_available()  # exactly what the command left behind, then stop
        err.read_available()
        os.close(exited_r)
    ui.ensure_line_start()
    return out.finish(), err.finish(), outcome, interrupted


def _truncate_pair(stdout: str, stderr: str, max_len: int | None) -> tuple[str, str]:
    """Fits stdout+stderr, stdout first, in max_output_length, a note inside the budget saying the rest was cut."""
    if max_len is None or len(stdout) + len(stderr) <= max_len:
        return stdout, stderr
    budget = max(0, max_len)  # a negative budget must truncate, never end-slice
    note = f"\n[max_output_length={max_len:,} reached; the terminal showed the rest]"
    if len(note) <= budget:  # the model reads a cut it is not told of as the whole output
        budget -= len(note)
    else:
        note = ""
    out = stdout[:budget]
    err = stderr[: budget - len(out)]
    if len(out) == len(stdout):
        err += note
    else:
        out += note
    return out, err


def _write_atomic(path: Path, text: str) -> None:
    """A patch's write: a symlink's target replaced whole, an update keeping its mode; the new inode leaves hard links and xattrs behind."""
    path = path.resolve()
    try:
        # rwx bits only: S_IMODE would carry setuid, setgid and sticky across a rewrite by model-authored text
        mode = path.stat().st_mode & _PERMISSION_BITS
    except FileNotFoundError:
        mode = content.OPEN_CREATION_MODE & ~_UMASK
    content.write_atomic(path, text, mode)


def _apply_patch_call(item, settings: Settings) -> dict:
    op = item.operation
    title = f"apply_patch {op.type} {op.path}"
    placeholder = "(no diff: delete)" if op.type == "delete_file" else "(empty diff)"
    ui.show_block(getattr(op, "diff", "") or placeholder, title)

    try:
        # the one resolver read_file uses too: generated files land in the output folder
        path = builtin_tools.resolve_path(op.path)
        # a write follows symlinks and an unlink removes the link itself, so the gate names where each lands
        landing = path.parent.resolve() / path.name if op.type == "delete_file" else path.resolve()
        replaces = op.type == "create_file" and landing.exists()
    except (OSError, ValueError, RuntimeError) as exc:
        # RuntimeError covers an unknown ~user or a symlink loop: a failed patch before any question, never a crash read as an interrupt
        return _patch_output(item.call_id, "failed", f"{type(exc).__name__}: {exc}")

    question = f"{op.type} {landing}, replacing the file there?" if replaces else f"{op.type} {landing}?"
    if not ui.confirm(question, _standing_yes(settings)):
        return _patch_output(item.call_id, "failed", "user declined the patch")
    try:
        if op.type == "create_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(path, apply_patch.apply_create(op.diff))
        elif op.type == "update_file":
            # bytes, decoded without newline translation, so the file's own line endings reach the engine
            original = path.read_bytes().decode("utf-8")
            _write_atomic(path, apply_patch.apply_update(original, op.diff))
        elif op.type == "delete_file":
            path.unlink()
        else:
            return _patch_output(item.call_id, "failed", f"unknown operation {op.type!r}")
    except (OSError, ValueError, RuntimeError, apply_patch.PatchError) as exc:
        # ValueError covers UnicodeDecodeError, RuntimeError a symlink loop formed after the gate: a failed patch, never a crash read as an interrupt
        return _patch_output(item.call_id, "failed", f"{type(exc).__name__}: {exc}")
    note = f"{op.type} applied to {op.path}" + (", replacing the file that was there" if replaces else "")
    ui.status(note)
    return _patch_output(item.call_id, "completed", note)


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
    except (ValueError, TypeError, RecursionError):
        args = str(item.arguments)
    ui.show_block(args, f"MCP {item.server_label} -> {item.name}")
    approve = ui.confirm(f"allow MCP tool {item.name!r} on {item.server_label!r}?", _standing_yes(settings))
    response: dict = {
        "type": "mcp_approval_response",
        "approval_request_id": item.id,
        "approve": approve,
    }
    if not approve:
        response["reason"] = "declined by user"
    return response
