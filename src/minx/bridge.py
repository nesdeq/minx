"""The minx half of every window: minx's own CLI and REPL in a child process, ui bound to JSON lines."""

from __future__ import annotations

import dataclasses
import functools
import itertools
import json
import os
import queue
import signal
import sys
import threading

from minx import __version__ as MINX_VERSION
from minx import cli, commands, memory, settings, ui
from minx.core import engine, events, stores
from minx.tools import executors, jobs, usertools

_EOF = object()

_REASONING_DELTA = "response.reasoning_summary_text.delta"
_CODE_DELTA = "response.code_interpreter_call_code.delta"


def take(inbox: queue.Queue):
    """Next item; the end marker stays queued so every later reader sees it too."""
    item = inbox.get()
    if item is _EOF:
        inbox.put(_EOF)
    return item


class Channel:
    """Events to the GUI, each line written whole even when SIGINT lands mid-call."""

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self._lock = threading.Lock()
        self._closed = False

    def emit(self, event: str, **fields) -> None:
        line = json.dumps({"ev": event, **fields}, ensure_ascii=False) + "\n"
        data = memoryview(line.encode("utf-8", "replace"))
        with self._lock:
            if self._closed:
                return
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
            try:
                while data:
                    data = data[os.write(self._fd, data):]
            except OSError:
                self._closed = True  # the GUI is gone; its EOF winds the session down
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)


class Inbox:
    """Requests from the GUI: lines and gate answers queue up, queries are served on arrival."""

    def __init__(self, fd: int, session: Session) -> None:
        self._fd = fd
        self._session = session
        self.lines: queue.Queue = queue.Queue()
        self.answers: queue.Queue = queue.Queue()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            with os.fdopen(self._fd, "rb") as stream:
                for raw in stream:
                    try:
                        self._route(raw)
                    except Exception as exc:
                        # one bad request must not end the reading, or the session would never learn the GUI closed
                        print(f"minx bridge: request skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
        finally:
            self._session.closing = True  # no further request or tool run from here on
            self.lines.put(_EOF)
            self.answers.put(_EOF)
            main = threading.main_thread().ident
            if self._session.busy and main is not None:
                # at the main thread, whose blocking wait only a signal delivered to it breaks; the closing guards end the rest
                signal.pthread_kill(main, signal.SIGINT)

    def _route(self, raw: bytes) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        op = message.get("op")
        if op == "line":
            self.lines.put(message)
        elif op == "answer":
            self.answers.put(message)
        elif op == "query":
            threading.Thread(target=self._session.answer_query, args=(message,), daemon=True).start()


class Session:
    """The ui functions, REPL input, and startup hooks minx runs under the GUI."""

    def __init__(self, channel: Channel) -> None:
        self.channel = channel
        self.inbox: Inbox | None = None
        self.repl = None
        self.busy = False
        self.closing = False
        self.request_id = None
        self.shell_open = False
        self.event_type = ""
        self.pending_prompts: list[str] = []
        self.attachment_names: list[str] = []
        self._gate_ids = itertools.count(1)

    def out(self, kind: str, msg: object) -> None:
        self.channel.emit("out", kind=kind, text=ui.strip_controls(str(msg)))

    def raw(self, text: str) -> None:
        if text:
            self.out("raw", text)

    def split(self) -> None:
        self.channel.emit("break")

    def reply(self) -> None:
        self.channel.emit("reply")

    def write_delta(self, text: str) -> None:
        if text:
            self.channel.emit("delta", text=text)

    def write_dim(self, text: str) -> None:
        if not text:
            return
        if self.shell_open:
            kind = "shell"
        elif self.event_type == _REASONING_DELTA:
            kind = "reasoning"
        elif self.event_type == _CODE_DELTA:
            kind = "code"
        else:
            kind = "dim"
        self.channel.emit("dim", kind=kind, text=text)

    def show_block(self, body: str, title: str) -> None:
        self.channel.emit("block", title=ui.reveal_controls(title), body=ui.reveal_controls(body))

    def confirm(self, prompt: str, auto_yes: bool = False) -> bool:
        if auto_yes:
            ui.info(f"{prompt} [auto-approved]")
            return True
        return self._gate(prompt, ("yes", "no")) == "yes"

    def confirm_shell(self, prompt: str, auto_yes: bool = False, auto_background: bool = False) -> str:
        if auto_background:
            ui.info(f"{prompt} [auto-backgrounded]")
            return "background"
        if auto_yes:
            ui.info(f"{prompt} [auto-approved]")
            return "yes"
        return self._gate(prompt, ("yes", "background", "no"))

    def _gate(self, prompt: str, choices: tuple[str, ...]) -> str:
        """Asks the GUI and waits; Ctrl+C raises through the wait as it does through input()."""
        assert self.inbox is not None
        gate_id = next(self._gate_ids)
        self.channel.emit("confirm", id=gate_id, prompt=ui.strip_controls(prompt), choices=list(choices))
        value = "interrupted"
        try:
            while True:
                answer = take(self.inbox.answers)
                if answer is _EOF:
                    value = "no"  # EOF declines, as it does at the terminal
                    break
                if answer.get("id") == gate_id and answer.get("value") in choices:
                    value = answer["value"]
                    break
        finally:
            self.channel.emit("confirm_end", id=gate_id, value=value)
        return value

    def print_citations(self, citations: list[dict]) -> None:
        urls, files = ui.cited(citations)
        if urls or files:
            self.channel.emit(
                "citations",
                urls=[{"url": url, "title": title} for url, title in urls.items()],
                files=list(files.values()),
            )

    def input(self, prompt: object = "") -> str:
        """The REPL's input(): reports the finished request, then waits for the next line."""
        assert self.inbox is not None
        self.busy = False
        self.channel.emit("idle", id=self.request_id, state=self.snapshot())
        self.request_id = None
        if self.pending_prompts:
            text = self.pending_prompts.pop(0)
            self.busy = True
            self.channel.emit("busy", id=None, text=text)
            return text
        message = take(self.inbox.lines)
        if message is _EOF:
            raise EOFError
        self.request_id = message.get("id")
        text = str(message.get("text", ""))
        self.busy = True
        self.channel.emit("busy", id=self.request_id)
        history = sys.modules.get("readline")
        entry = text.strip()
        # readline's history file holds one line per entry, so a multi-line message would come back as several
        if message.get("history") and history is not None and entry and "\n" not in entry:
            history.add_history(entry)
        return text

    def snapshot(self) -> dict:
        """Everything the GUI shows about the session, as plain JSON."""
        repl = self.repl
        assert repl is not None  # input() asks for it, and runs only once the banner has handed the session over
        s = repl.settings
        if not repl.attachments:
            self.attachment_names.clear()  # sent with the last message
        usage = repl.usage
        backend = memory.get()
        return {
            "model": s.model,
            "instructions": s.instructions,
            "effort": s.effort,
            "summary": s.summary,
            "show_reasoning": s.show_reasoning,
            "reasoning_context": s.reasoning_context,
            "verbosity": s.verbosity,
            "temperature": s.temperature,
            "top_p": s.top_p,
            "max_output_tokens": s.max_output_tokens,
            "tool_choice": s.tool_choice,
            "parallel_tool_calls": s.parallel_tool_calls,
            "service_tier": s.service_tier,
            "cache_retention": s.cache_retention,
            "cache_key": s.cache_key,
            "enabled_tools": [key for key in settings.TOOL_KEYS if key in s.enabled_tools],
            "image": dataclasses.asdict(s.image),
            "mcp_servers": [
                {
                    "label": server.label,
                    "url": server.url,
                    "require_approval": server.require_approval,
                    "authorized": server.authorization is not None,
                }
                for server in s.mcp_servers
            ],
            "vector_store_ids": list(s.vector_store_ids),
            "web_allowed_domains": list(s.web_allowed_domains),
            "web_blocked_domains": list(s.web_blocked_domains),
            "web_context_size": s.web_context_size,
            "ci_memory_limit": s.ci_memory_limit,
            "out_dir": str(s.out_dir),
            "stats": s.stats,
            "log_json": s.log_json,
            "log_path": str(repl.log_path) if repl.log_path else None,
            "yes": s.yes,
            "auto": s.auto,
            "stall_notice_seconds": s.stall_notice_seconds,
            "auto_compact_threshold": s.auto_compact_threshold,
            "memory_dir": str(s.memory_dir),
            "memory_user": backend.user_id if backend is not None else s.memory_user,
            "memory_digest": s.memory_digest,
            "usertools": s.usertools,
            "user_tools": [definition["name"] for definition in usertools.definitions()],
            "history_items": len(repl.state.history),
            "context_tokens": repl.last_context_tokens,
            "context_window": settings.window_for(s.model),
            "attachments": list(self.attachment_names),
            "usage": {"summary": usage.summary()},
            "jobs": self.job_list(),
        }

    @staticmethod
    def job_list() -> list[dict]:
        return [
            {
                "id": job.id,
                "status": jobs.describe(job),
                "running": job.exit_code is None,
                "commands": list(job.commands),
                "log": str(job.log_path),
            }
            for job in jobs.listing()
        ]

    def answer_query(self, message: dict) -> None:
        """Read-only lookups, served off the main thread so they work mid-turn."""
        name, arg = message.get("name"), message.get("arg")
        try:
            if name == "memory_list":
                entries = memory.list_entries()
                if entries and entries[0].startswith("error:"):
                    self._failed(message, entries[0])
                    return
                # entries can be model or web text; job logs stay raw for the window's own terminal filter
                data: object = [ui.strip_controls(entry) for entry in entries]
            elif name == "memory_search":
                found = memory.tool_search(str(arg or ""), None)
                if found.startswith("error:"):
                    self._failed(message, found)
                    return
                data = ui.strip_controls(found)
            elif name == "jobs":
                data = self.job_list()
            elif name == "job_log":
                job = jobs.get(int(str(arg)))
                if job is None:
                    raise ValueError(f"no job {arg!r}")
                data = jobs.read_log(job)
            else:
                raise ValueError(f"unknown query {name!r}")
        except Exception as exc:
            self._failed(message, f"{type(exc).__name__}: {exc}")
            return
        self.channel.emit("result", id=message.get("id"), ok=True, data=data)

    def _failed(self, message: dict, text: str) -> None:
        """A query's failure, as a failure: memory answers its own errors as "error:" text, which must not arrive as data."""
        self.channel.emit("result", id=message.get("id"), ok=False, data=text.removeprefix("error: "))

    def render_stream(self, original):
        """Tags each stream event so dim text knows its source, and announces saved images."""

        def render(stream, ctx):
            announced = 0

            def tagged():
                nonlocal announced
                for event in stream:
                    self.event_type = getattr(event, "type", "")
                    yield event
                    announced = self._announce_images(ctx, announced)

            try:
                return original(tagged(), ctx)
            finally:
                self.event_type = ""
                self._announce_images(ctx, announced)

        return render

    def _announce_images(self, ctx, announced: int) -> int:
        for path in ctx.saved_images[announced:]:
            self.channel.emit("image", path=str(path))
        return len(ctx.saved_images)

    def run_live(self, original):
        """Frames one approved shell command so its output gets a block of its own."""

        def run(cmd, timeout_s, capture_limit=None, cwd=None):
            self.channel.emit("shell_start", command=ui.strip_controls(cmd))
            self.shell_open = True
            result = None
            try:
                result = original(cmd, timeout_s, capture_limit, cwd)
            finally:
                self.shell_open = False
                self.channel.emit(
                    "shell_end",
                    outcome=result[2] if result else {"type": "error"},
                    interrupted=bool(result and result[3]),
                )
            return result

        return run

    def guard(self, original):
        """A step of the turn loop that a closed GUI refuses, ending the turn as Ctrl+C would."""

        def run(*args, **kwargs):
            if self.closing:
                raise KeyboardInterrupt
            return original(*args, **kwargs)

        return run

    def unless_closing(self, original):
        """A step between turns, skipped once the GUI has closed."""

        def run(*args, **kwargs):
            if not self.closing:
                original(*args, **kwargs)

        return run

    def attach(self, original):
        """/attach, remembering the path of each attachment it queues."""

        def run(repl, arg: str):
            before = len(repl.attachments)
            result = original(repl, arg)
            if len(repl.attachments) > before:
                self.attachment_names.append(arg)
            return result

        return run

    def detach(self, repl, arg: str):
        """/ui-detach <index|all>: drops queued attachments."""
        if arg == "all":
            repl.attachments = []
            self.attachment_names.clear()
            ui.status("attachments cleared")
            return
        index = int(arg)
        if not 0 <= index < len(repl.attachments):
            ui.warn(f"no attachment {arg!r}")
            return
        del repl.attachments[index]
        ui.status(f"attachment removed: {self.attachment_names.pop(index)}")

    @staticmethod
    def files_add(repl, arg: str):
        """/ui-files-add <path>: /files add for a path that may hold spaces."""
        if not arg:
            ui.warn("usage: /ui-files-add <path>")
            return
        stores.add_file(repl.client, repl.settings, arg)

    def parse_args(self, original):
        """minx's argv parser; a --prompt becomes the first message of a session that stays open."""

        def parse(argv):
            args = original(argv)
            if args.prompt:
                self.pending_prompts.append(args.prompt)
                args.prompt = None
            return args

        return parse

    def banner(self, original):
        """The startup banner's headline, which is also the first sight of the session."""

        def show(repl):
            self.repl = repl
            info = ui.info
            ui.info = lambda _msg: None  # the tools, cache and output line; the sidebar shows all of it
            try:
                original(repl)
            finally:
                ui.info = info

        return show

    def init_readline(self, original):
        """readline setup, handing its loaded history to the composer."""

        def init(session_settings):
            path = original(session_settings)
            history = sys.modules.get("readline")
            if path is not None and history is not None:
                items = (
                    history.get_history_item(n)
                    for n in range(1, history.get_current_history_length() + 1)
                )
                self.channel.emit("history", items=[item for item in items if item])
            return path

        return init

    def bind(self) -> None:
        """Points minx's output, gates, and REPL input at the GUI."""
        ui.set_color(False)  # replies arrive as raw markdown; the GUI renders them
        for kind in ("status", "info", "plain", "warn", "error"):
            setattr(ui, kind, functools.partial(self.out, kind))
        ui._line = functools.partial(self.out, "line")
        ui._raw = self.raw  # every ui writer that calls it is bound here; one added later arrives as a line, not on the stderr pipe
        ui.ensure_line_start = self.split
        ui.newline = self.split
        ui.rule = lambda: None
        ui.write_reply_prefix = self.reply
        ui.write_delta = self.write_delta
        ui.write_dim = self.write_dim
        ui.show_block = self.show_block
        ui.confirm = self.confirm
        ui.confirm_shell = self.confirm_shell
        ui.print_citations = self.print_citations
        events.render_stream = self.render_stream(events.render_stream)
        executors._run_live = self.run_live(executors._run_live)
        engine.build_request = self.guard(engine.build_request)
        executors._execute = self.guard(executors._execute)
        engine.maybe_auto_compact = self.unless_closing(engine.maybe_auto_compact)
        cli.parse_args = self.parse_args(cli.parse_args)
        cli.banner = self.banner(cli.banner)
        cli._init_readline = self.init_readline(cli._init_readline)
        cli.input = self.input  # type: ignore[attr-defined]
        commands._COMMANDS["attach"] = self.attach(commands._COMMANDS["attach"])
        commands._COMMANDS["ui-detach"] = self.detach
        commands._COMMANDS["ui-files-add"] = self.files_add


def hello() -> dict:
    """The vocabularies and defaults the GUI builds its controls from."""
    return {
        "minx_version": MINX_VERSION,
        "default_model": settings.DEFAULT_MODEL,
        "default_instructions": settings.DEFAULT_INSTRUCTIONS,
        "models": list(settings.PRICES),
        "model_data_verified": settings.MODEL_DATA_VERIFIED,
        "vocab": {
            "effort": settings.EFFORTS,
            "verbosity": settings.VERBOSITIES,
            "summary": settings.SUMMARIES,
            "reasoning_context": settings.REASONING_CONTEXTS,
            "service_tier": settings.SERVICE_TIERS,
            "cache_retention": settings.CACHE_RETENTIONS,
            "tool_choice": settings.TOOL_CHOICES,
            "web_context": settings.SEARCH_CONTEXT_SIZES,
            "tool_keys": settings.TOOL_KEYS,
            "image_size": settings.IMAGE_SIZES,
            "image_quality": settings.IMAGE_QUALITIES,
            "image_format": settings.IMAGE_FORMATS,
            "image_background": settings.IMAGE_BACKGROUNDS,
            "image_fidelity": settings.IMAGE_FIDELITIES,
        },
    }


def main() -> None:
    """argv: request fd, event fd, then minx's own switches."""
    request_fd, event_fd = int(sys.argv[1]), int(sys.argv[2])
    for fd in (request_fd, event_fd):
        os.set_inheritable(fd, False)
    channel = Channel(event_fd)
    session = Session(channel)
    session.inbox = Inbox(request_fd, session)
    channel.emit("hello", **hello())
    session.bind()
    session.inbox.start()
    try:
        cli.main(sys.argv[3:])
    except KeyboardInterrupt:
        sys.exit(executors.SIGINT_EXIT)
