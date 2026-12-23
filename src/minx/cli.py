"""The terminal harness: saved settings and argv to Settings, the eager startup checks, memory, and the REPL loop."""

from __future__ import annotations

import argparse
import fcntl
import io
import os
import sys
from http import HTTPStatus
from pathlib import Path

try:
    import readline
except ImportError:
    pass

from openai import APIError, APIStatusError, OpenAI, OpenAIError

from minx import __version__, commands, memory, saved, ui
from minx.core import connection, content, conversation, engine
from minx.settings import (
    AUTO_COMPACT_RANGE,
    CACHE_RETENTIONS,
    CI_MEMORY_LIMITS,
    DEFAULT_MODEL,
    EFFORTS,
    IMAGE_BACKGROUNDS,
    IMAGE_FIDELITIES,
    IMAGE_FORMATS,
    IMAGE_QUALITIES,
    IMAGE_SIZES,
    MCP_APPROVALS,
    MIN_OUTPUT_TOKENS,
    MODEL_DATA_VERIFIED,
    NARROW_VALUES,
    REASONING_CONTEXTS,
    SEARCH_CONTEXT_SIZES,
    SERVICE_TIERS,
    STALL_NOTICE_RANGE,
    SUMMARIES,
    TEMPERATURE_RANGE,
    TOOL_CHOICES,
    TOOL_KEYS,
    TOP_P_RANGE,
    VERBOSITIES,
    McpServer,
    Settings,
    bounded_float,
    dated_out_dir,
    default_memory_dir,
    narrow_value_note,
    output_link,
    output_root,
    output_tokens,
)
from minx.tools import builtin_tools, clienttools, executors, jobs, usertools

# the functions group's tools, which --function offers or withholds one by one
_FUNCTIONS = tuple(definition["name"] for definition in builtin_tools.FUNCTION_DEFINITIONS)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="minx",
        allow_abbrev=False,  # a flag means itself; no prefix stands in for another
        description="Chat harness on the OpenAI Responses API: "
        "streaming, prompt caching, function/custom tools, web search, image "
        "generation, local shell, apply_patch, code interpreter, file search, "
        "remote MCP, and stateless (store=false) threading with mem0 memory.",
    )
    p.add_argument("--version", action="version", version=f"minx {__version__}")
    p.add_argument("--cli", action="store_true",
                   help="run in this terminal instead of opening this platform's window")
    p.add_argument("--bridge", action="store_true",
                   help="serve a program instead: requests on stdin and events on stdout, one JSON "
                        "object per line; everything else minx prints goes to stderr")
    p.add_argument("--model", help=f"model id (default {DEFAULT_MODEL})")
    p.add_argument("--prompt", help="the first message; under --cli, that one turn runs and minx exits")
    p.add_argument("--system",
                   help='replace the default system instructions; for a file, pass "$(cat path)"')
    p.add_argument("--memory-instructions", metavar="TEXT",
                   help='replace the memory policy appended to the instructions, verbatim; "" drops it')
    p.add_argument("--effort", choices=EFFORTS, help="reasoning effort")
    p.add_argument("--verbosity", choices=VERBOSITIES, help="text verbosity")
    p.add_argument("--summary", choices=SUMMARIES, help="reasoning summary style")
    p.add_argument("--reasoning-context", choices=REASONING_CONTEXTS,
                   help="which reasoning items replay on later turns")
    p.add_argument("--stall-notice", type=float, metavar="SECONDS",
                   help="notice after this much silence, the wait for a request's first byte included (0 disables)")
    p.add_argument("--auto-compact", type=float, metavar="FRACTION",
                   help="compact history past this fraction of the "
                        f"context window (default {Settings.auto_compact_threshold:g}; 0 disables)")
    p.add_argument("--auto-compact-tokens", type=int, metavar="TOKENS",
                   help="compact history past this many tokens instead of the fraction of the window")
    p.add_argument("--temperature", type=float, help="only sent at effort none")
    p.add_argument("--top-p", type=float, help="only sent at effort none")
    p.add_argument("--max-output-tokens", type=int, help=f"at least {MIN_OUTPUT_TOKENS}, the API's floor")
    p.add_argument("--service-tier", choices=SERVICE_TIERS)
    p.add_argument("--cache-retention", choices=CACHE_RETENTIONS)
    p.add_argument("--tool-choice", choices=TOOL_CHOICES)
    p.add_argument("--no-parallel-tools", action="store_true")
    p.add_argument("--tool", action="append", metavar="GROUP[=on|off]",
                   help="turn a tool group on (bare) or off (repeatable, last one wins): "
                        + ", ".join(TOOL_KEYS))
    p.add_argument("--function", action="append", metavar="NAME[=on|off]",
                   help="offer (bare) or withhold one tool of the functions group (repeatable, "
                        "last one wins): " + ", ".join(_FUNCTIONS))
    p.add_argument("--client-tools", metavar="JSON",
                   help="the --bridge client's own strict function tools, a JSON array; it answers "
                        "their calls; for a file, pass \"$(cat path)\"")
    p.add_argument(
        "--mcp",
        action="append",
        metavar=f"LABEL=URL[;auth=TOKEN][;approve={'|'.join(MCP_APPROVALS)}]",
        help="add a remote MCP server (repeatable)",
    )
    p.add_argument("--vector-store", action="append", help="attach a vector store id")
    p.add_argument("--image-model", help="image_generation model override")
    p.add_argument("--image-size", choices=IMAGE_SIZES)
    p.add_argument("--image-quality", choices=IMAGE_QUALITIES)
    p.add_argument("--image-format", choices=IMAGE_FORMATS)
    p.add_argument("--image-background", choices=IMAGE_BACKGROUNDS)
    p.add_argument("--image-fidelity", choices=IMAGE_FIDELITIES)
    p.add_argument("--web-context", choices=SEARCH_CONTEXT_SIZES)
    p.add_argument("--allow-domain", action="append", help="web search domain allowlist")
    p.add_argument("--block-domain", action="append", help="web search domain blocklist")
    p.add_argument("--ci-memory", choices=CI_MEMORY_LIMITS)
    p.add_argument("--out-dir",
                   help="write images, downloads and logs here instead of the day's "
                        "folder under the output root")
    p.add_argument("--memory-dir", help="memory location (default ~/.minx)")
    p.add_argument("--memory-user", help="mem0 user id (default OS user)")
    p.add_argument("--no-usertools", action="store_true",
                   help="disable model-created tools (create_tool)")
    p.add_argument("--reasoning", action="store_true",
                   help="show reasoning summaries (default off)")
    p.add_argument("--stats", action="store_true",
                   help="print the per-turn token/cost line (default off; /stats toggles)")
    p.add_argument("--log-json", action="store_true", help="log requests/responses as JSONL")
    p.add_argument("--yes", action="store_true",
                   help="approve the y/N gates without asking and run shell calls in the "
                        "foreground; create_tool still asks")
    p.add_argument("--auto", action="store_true",
                   help="answer every approval gate without asking: shell calls go to the "
                        "background, every other gate is approved")
    p.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    return p.parse_args(argv)


def _toggle(spec: str, flag: str, keys: tuple[str, ...]) -> tuple[str, bool]:
    """One --tool or --function spec: "shell" turns it on, "shell=off" turns it off."""
    key, sep, state = spec.partition("=")
    if key not in keys:
        raise ValueError(f"{flag} expects one of {', '.join(keys)}, got {key!r}")
    if sep and state not in ("on", "off"):
        raise ValueError(f"{flag} {key} expects on or off, got {state!r}")
    return key, state != "off"


def _parse_mcp(spec: str) -> McpServer:
    head, *rest = spec.split(";")
    # a ";" inside the url is part of the url; only a known option key separates
    while rest and not rest[0].startswith(("auth=", "approve=")):
        head += ";" + rest.pop(0)
    label, _, url = head.partition("=")
    if not label.strip() or not url.strip():
        raise ValueError(f"--mcp expects LABEL=URL, got {spec!r}")
    server = McpServer(label=label, url=url)
    for token in rest:
        key, _, value = token.partition("=")
        if key == "auth" and value.strip():
            server.authorization = value
        elif key == "approve" and value in MCP_APPROVALS:
            server.require_approval = value
        else:
            raise ValueError(f"unknown --mcp option {token!r}")
    return server


def _memory_dir(args: argparse.Namespace) -> Path:
    # absolute where argv enters: every child runs in the day folder, and ~/Offline/MINX would resolve a relative target from ~/Offline
    return Path(args.memory_dir).expanduser().absolute() if _given(args.memory_dir, "--memory-dir") else default_memory_dir()


def _given(value: str | None, flag: str) -> bool:
    """Whether a text switch was passed; an empty or blank one is a usage error rather than silently ignored."""
    if value is None:
        return False
    if not value.strip():
        raise ValueError(f"{flag} needs a value; an empty one means nothing")
    return True


def _entries(values: list[str] | None, flag: str) -> list[str]:
    """A repeatable switch's values, each held to the same rule as a single text switch."""
    return [value for value in values or [] if _given(value, flag)]


def build_settings(args: argparse.Namespace, base: Settings | None = None) -> Settings:
    """Applies argv over base, the saved settings at startup, or over the defaults."""
    s = base if base is not None else Settings()
    if _given(args.model, "--model"):
        s.model = args.model
    if _given(args.system, "--system"):
        s.instructions = args.system
    if args.memory_instructions is not None:
        s.memory_instructions = args.memory_instructions  # "" too: an empty policy is a choice here, not a slip
    if args.effort:
        s.effort = args.effort
    if args.verbosity:
        s.verbosity = args.verbosity
    if args.summary:
        s.summary = args.summary
    if args.reasoning_context:
        s.reasoning_context = args.reasoning_context
    if args.stall_notice is not None:
        s.stall_notice_seconds = bounded_float(args.stall_notice, *STALL_NOTICE_RANGE, "--stall-notice")
    if args.auto_compact is not None:
        s.auto_compact_threshold = bounded_float(args.auto_compact, *AUTO_COMPACT_RANGE, "--auto-compact")
    if args.auto_compact_tokens is not None:
        if args.auto_compact_tokens < 1:
            raise ValueError("--auto-compact-tokens must be a whole number of at least 1")
        s.auto_compact_tokens = args.auto_compact_tokens
    if args.temperature is not None:
        s.temperature = bounded_float(args.temperature, *TEMPERATURE_RANGE, "--temperature")
    if args.top_p is not None:
        s.top_p = bounded_float(args.top_p, *TOP_P_RANGE, "--top-p")
    if args.max_output_tokens is not None:
        s.max_output_tokens = output_tokens(args.max_output_tokens, "--max-output-tokens")
    if args.service_tier:
        s.service_tier = args.service_tier
    if args.cache_retention:
        s.cache_retention = args.cache_retention
    if args.tool_choice:
        s.tool_choice = args.tool_choice
    if args.no_parallel_tools:
        s.parallel_tool_calls = False
    for spec in args.tool or []:
        key, on = _toggle(spec, "--tool", TOOL_KEYS)
        if on:
            s.enable_tool(key)  # displaces an API-rival group; the last spec wins
        else:
            s.enabled_tools.discard(key)
    for spec in args.function or []:
        name, on = _toggle(spec, "--function", _FUNCTIONS)
        if on:
            s.disabled_functions.discard(name)
        else:
            s.disabled_functions.add(name)
    if args.client_tools is not None:
        if not args.bridge:
            raise ValueError("--client-tools needs --bridge, whose client answers them")
        s.client_tools = clienttools.parse(args.client_tools)
    for spec in args.mcp or []:
        server = _parse_mcp(spec)
        if s.add_mcp_server(server):
            ui.warn(f"MCP server {server.label} replaced: labels are unique")
        s.enable_tool("mcp")
    for store_id in _entries(args.vector_store, "--vector-store"):
        if store_id not in s.vector_store_ids:
            s.vector_store_ids.append(store_id)
        s.enable_tool("file_search")
    if _given(args.image_model, "--image-model"):
        s.image.model = args.image_model
    if args.image_size:
        s.image.size = args.image_size
    if args.image_quality:
        s.image.quality = args.image_quality
    if args.image_format:
        s.image.output_format = args.image_format
    if args.image_background:
        s.image.background = args.image_background
    if args.image_fidelity:
        s.image.input_fidelity = args.image_fidelity
    if args.web_context:
        s.web_context_size = args.web_context
    s.web_allowed_domains = _entries(args.allow_domain, "--allow-domain")
    s.web_blocked_domains = _entries(args.block_domain, "--block-domain")
    if args.ci_memory:
        s.ci_memory_limit = args.ci_memory
    s.memory_dir = _memory_dir(args)
    # an explicit --out-dir is taken as given, ~ expanded and made absolute as the memory dir is; otherwise the day's folder under the root
    s.out_dir = Path(args.out_dir).expanduser().absolute() if _given(args.out_dir, "--out-dir") else dated_out_dir(s.memory_dir)
    if _given(args.memory_user, "--memory-user"):
        s.memory_user = args.memory_user
    if args.no_usertools:
        s.usertools = False
    if args.reasoning:
        s.show_reasoning = True
    if args.stats:
        s.stats = True
    if args.log_json:
        s.log_json = True
    if args.yes:
        s.yes = True
    if args.auto:
        s.auto = True
    return s


def _warn_settings(settings: Settings) -> None:
    """Warns about chosen values, from the file or a switch alike, that some models reject or that are never sent."""
    defaults = Settings()
    for field in NARROW_VALUES:
        value = getattr(settings, field)
        note = narrow_value_note(field, value) if value != getattr(defaults, field) else None
        if note:
            ui.warn(note)
    for field in ("temperature", "top_p"):
        note = settings.sampling_note(field)
        if note:
            ui.warn(note)


def _warn_model_data(settings: Settings) -> None:
    """An unknown model loses cost estimates and auto-compaction; say so up front."""
    missing = settings.model_data_notes()
    if missing:
        ui.warn(
            f"{settings.model}: " + "; ".join(missing)
            + f" (tables verified {MODEL_DATA_VERIFIED})"
        )


def banner(repl: engine.Repl) -> None:
    s = repl.settings
    tools = ", ".join(k for k in TOOL_KEYS if k in s.enabled_tools) or "none"
    digest = "digest loaded" if s.memory_digest else "digest empty"
    name = ui.paint("minx", ui.BOLD, ui.MAGENTA)
    model = ui.paint(s.model, ui.BOLD)
    custom = f" · {usertools.count()} user tool(s)" if s.usertools and usertools.count() else ""
    ui.plain(f"{name} {model} · stateless · memory=mem0+auto ({digest})")
    ui.info(
        f"tools: {tools}{custom} · cache {s.cache_retention} (key {s.cache_key}) · "
        f"out: {s.out_dir} · /help"
    )


def _claim(memory_dir: Path) -> int:
    """Holds <memory-dir>/lock for as long as the returned fd is open, so a second minx on the same memory stops with a plain reason."""
    memory_dir.mkdir(mode=content.PRIVATE_DIR, parents=True, exist_ok=True)
    fd = os.open(memory_dir / "lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, content.PRIVATE_FILE)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise ValueError(
            f"{memory_dir} is in use by another minx; one minx per memory directory (--memory-dir picks another)"
        ) from None
    # readline leaves history-<pid>.tmp behind when it dies mid-write; with the lock held, no live minx owns one
    for stale in memory_dir.glob("history-*.tmp"):
        stale.unlink(missing_ok=True)
    return fd


def _check_model(client, settings: Settings, args: argparse.Namespace, store: saved.Saved) -> None:
    """Asks the API for the model before the first turn, naming which of model, key or API is at fault; exits 1 on any."""
    try:
        client.models.retrieve(settings.model)  # eager: fail on bad key/model now
    except APIStatusError as exc:
        if exc.status_code == HTTPStatus.NOT_FOUND:
            ui.error(f"cannot use model {settings.model!r}: {exc}")
            if args.model is None and "model" in store.values:
                ui.info(
                    f"the model is saved in {store.path}; --model overrides it for one launch, and in that "
                    "session /set reset clears it or /model with a different model saves over it"
                )
        elif exc.status_code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            ui.error(f"the API refused the key ({exc.status_code}): {exc} (is OPENAI_API_KEY right?)")
        else:
            ui.error(f"the API is unavailable ({exc.status_code}): {exc}")
        sys.exit(1)
    except APIError as exc:
        ui.error(f"cannot reach the API: {exc}")
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.no_color:
        ui.set_color(False)
    if isinstance(sys.stdin, io.TextIOWrapper):
        # an undecodable byte raises out of input() otherwise, and every line read in the same chunk goes with it
        sys.stdin.reconfigure(errors="replace")
    try:
        _given(args.prompt, "--prompt")
        memory_dir = _memory_dir(args)
        lock = _claim(memory_dir)  # before the settings file is read, which another minx could be rewriting
    except (ValueError, OSError, RuntimeError) as exc:
        # RuntimeError: Path.expanduser on an unknown ~user, via --memory-dir
        ui.error(str(exc))
        sys.exit(2)
    try:
        _session(args, memory_dir)
    except KeyboardInterrupt:
        # what the turn, prompt and command handlers leave: startup itself, the model check and memory's warmup among it
        ui.ensure_line_start()
        ui.warn("interrupted")
        sys.exit(executors.SIGINT_EXIT)
    finally:
        os.close(lock)


def _session(args: argparse.Namespace, memory_dir: Path) -> None:
    """Everything main does while it holds the memory dir: settings, the eager checks, memory, then one turn or the REPL."""
    try:
        store = saved.Saved(memory_dir)
        base = Settings()
        problems = store.load(base)
        settings = build_settings(args, base)
    except (ValueError, OSError, RuntimeError) as exc:
        ui.error(str(exc))
        sys.exit(2)
    for problem in problems:
        ui.warn(problem)
    if store.values.get("auto") is True and not args.auto:
        ui.warn(f"auto is on from {store.path}: every approval gate answers itself; /auto off asks again")
    _warn_settings(settings)
    store.track(settings)  # this launch's switches stay out of the file
    try:
        client = OpenAI()
    except OpenAIError as exc:
        ui.error(f"{exc} (is OPENAI_API_KEY set?)")
        sys.exit(1)
    _check_model(client, settings, args, store)
    _warn_model_data(settings)

    try:
        memory.configure(settings)
    except memory.MemoryBackendError as exc:
        # memory is not optional: a broken store stops startup like a bad key
        ui.error(f"{exc} (memory is required; minx does not start without it)")
        sys.exit(2)
    history_path = None
    try:
        # the link is for a person browsing outputs; a program's minx, often on a memory dir of its own, leaves it alone
        if not args.bridge:
            _link_output(settings)
        # core saves and forgets push the fresh digest straight into the prompt
        memory.set_digest_listener(lambda text: setattr(settings, "memory_digest", text))
        settings.memory_digest = memory.digest()
        builtin_tools.configure(settings.out_dir)  # scripts run there; relative paths resolve there
        if settings.usertools:
            usertools.configure(settings.memory_dir / "tools", clienttools.names(settings))

        repl = engine.Repl(
            client, settings, conversation.StatelessState(), conversation.SessionUsage(), saved=store
        )

        if args.prompt is not None:
            prompt = content.encodable(args.prompt)
            finished = False
            try:
                repl.transcript.append(("you", prompt))
                finished = engine.run_turn(repl, [content.user_message(prompt, [])])
            except KeyboardInterrupt:
                ui.ensure_line_start()
                ui.warn("turn interrupted")
            except Exception as exc:  # a one-shot run must still flush and report
                ui.ensure_line_start()
                ui.error(f"unexpected error: {type(exc).__name__}: {exc}")
            if not finished:
                raise SystemExit(1)  # the finally flushes first; a script sees the turn did not finish
            return

        repl.connection = connection.Connection(client)
        banner(repl)
        history_path = _init_readline(settings)
        _repl_loop(repl)
        if repl.usage.calls:
            ui.info("session: " + repl.usage.summary())
    finally:
        _save_history(history_path)
        _report_jobs(settings)  # first: a second Ctrl+C in the flush must not cost the report
        memory.flush()


def _link_output(settings: Settings) -> None:
    """Points ~/Offline/MINX at the output root; whatever already holds that path is left exactly as it is."""
    root, link = output_root(settings.memory_dir), output_link()
    try:
        root.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            if link.resolve() != root.resolve():
                ui.warn(f"{link} points at {link.resolve()}, not {root}; left alone")
            return
        if link.exists():
            ui.warn(f"{link} exists and is not a symlink; left alone")
            return
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(root, target_is_directory=True)
        ui.status(f"{link} -> {root}")
    except OSError as exc:
        ui.warn(f"output link not created: {exc}")


def _report_jobs(settings) -> None:
    left = jobs.running()
    if left:
        ui.info(
            f"{len(left)} background job(s) still running (detached); "
            f"logs in {settings.out_dir / 'jobs'}"
        )


def _init_readline(settings) -> Path | None:
    """Binds Ctrl+R and loads past REPL lines; returns the history path to save back to, or None without readline."""
    if "readline" not in sys.modules:
        return None
    # libedit (the macOS default) leaves ^R unbound; GNU readline binds it already
    if "libedit" in (readline.__doc__ or ""):
        readline.parse_and_bind("bind ^R em-inc-search-prev")
    else:
        readline.parse_and_bind("Control-r: reverse-search-history")
    path = settings.memory_dir / "history"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            readline.read_history_file(path)
    except OSError as exc:
        ui.warn(f"input history not loaded: {exc}")
        return None
    return path


def _save_history(path: Path | None) -> None:
    """Writes the REPL's lines back, owner-only since they are what was said; the file keeps every line, as readline's own does."""
    if path is None:
        return
    try:
        readline.write_history_file(path)
        path.chmod(content.PRIVATE_FILE)
    except OSError as exc:
        ui.warn(f"input history not saved: {exc}")


def _repl_loop(repl: engine.Repl) -> None:
    while True:
        # the whole wait for a line sits in the try: a Ctrl+C anywhere in it, a GUI's Stop included, is only a fresh prompt
        try:
            ui.rule()
            ui.ensure_line_start()
            prompt = ui.prompt_string()
            ui.prompt_open(prompt)
            try:
                line = input(prompt)
            finally:
                ui.prompt_open(None)
        except EOFError:
            ui.newline()
            break
        except KeyboardInterrupt:
            ui.newline()
            continue
        line = line.strip()
        if not line:
            continue
        if line.startswith("/"):
            try:
                if not commands.handle(repl, line):
                    break
            except KeyboardInterrupt:
                # a second one, in what handle does after the first
                ui.ensure_line_start()
                ui.warn("command interrupted")
            except Exception as exc:
                # last resort: no command may take the session down
                ui.ensure_line_start()
                ui.error(f"unexpected error: {type(exc).__name__}: {exc}")
            continue
        try:
            # from the line read to the turn's end: a Ctrl+C anywhere here interrupts the turn, never minx
            line = content.encodable(line)
            repl.transcript.append(("you", line))
            items = [content.user_message(line, repl.attachments)]
            repl.attachments = []
            engine.run_turn(repl, items)
            engine.maybe_auto_compact(repl)
        except KeyboardInterrupt:
            ui.ensure_line_start()
            ui.warn("turn interrupted")
        except Exception as exc:
            # last resort: the REPL must survive any turn
            ui.ensure_line_start()
            ui.error(f"unexpected error: {type(exc).__name__}: {exc}")
