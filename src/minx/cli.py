"""The terminal harness: saved settings and argv to Settings, the eager startup checks, memory, and the REPL loop."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    import readline
except ImportError:
    pass

from openai import APIError, APIStatusError, OpenAI, OpenAIError

from minx import commands, memory, saved, ui
from minx.core import content, conversation, engine
from minx.settings import (
    CACHE_RETENTIONS,
    DEFAULT_MODEL,
    EFFORTS,
    IMAGE_BACKGROUNDS,
    IMAGE_FIDELITIES,
    IMAGE_FORMATS,
    IMAGE_QUALITIES,
    IMAGE_SIZES,
    MODEL_DATA_VERIFIED,
    REASONING_CONTEXTS,
    SEARCH_CONTEXT_SIZES,
    SERVICE_TIERS,
    SUMMARIES,
    TOOL_CHOICES,
    TOOL_KEYS,
    VERBOSITIES,
    McpServer,
    Settings,
    bounded_float,
    dated_out_dir,
    default_memory_dir,
    narrow_value_note,
    output_link,
    output_root,
    price_for,
    window_for,
)
from minx.tools import builtin_tools, jobs, usertools


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="minx",
        allow_abbrev=False,  # a flag means itself; no prefix stands in for another
        description="Chat harness exercising the full OpenAI Responses API surface: "
        "streaming, prompt caching, function/custom tools, web search, image "
        "generation, local shell, apply_patch, code interpreter, file search, "
        "remote MCP, and stateless (store=false) threading with mem0 memory.",
    )
    p.add_argument("--cli", action="store_true",
                   help="run in this terminal instead of opening this platform's window")
    p.add_argument("--model", help=f"model id (default {DEFAULT_MODEL})")
    p.add_argument("--prompt", help="one-shot prompt: run a single turn and exit")
    p.add_argument("--system",
                   help='replace the default system instructions; for a file, pass "$(cat path)"')
    p.add_argument("--effort", choices=EFFORTS, help="reasoning effort")
    p.add_argument("--verbosity", choices=VERBOSITIES, help="text verbosity")
    p.add_argument("--summary", choices=SUMMARIES, help="reasoning summary style")
    p.add_argument("--reasoning-context", choices=REASONING_CONTEXTS,
                   help="which reasoning items replay on later turns")
    p.add_argument("--stall-notice", type=float, metavar="SECONDS",
                   help="notice after this much mid-stream silence (0 disables)")
    p.add_argument("--auto-compact", type=float, metavar="FRACTION",
                   help="compact history past this fraction of the "
                        "context window (default 0.8; 0 disables)")
    p.add_argument("--temperature", type=float, help="only honored at effort none")
    p.add_argument("--top-p", type=float, help="only honored at effort none")
    p.add_argument("--max-output-tokens", type=int)
    p.add_argument("--service-tier", choices=SERVICE_TIERS)
    p.add_argument("--cache-retention", choices=CACHE_RETENTIONS)
    p.add_argument("--tool-choice", choices=TOOL_CHOICES)
    p.add_argument("--no-parallel-tools", action="store_true")
    p.add_argument("--tool", action="append", metavar="GROUP[=on|off]",
                   help="turn a tool group on (bare) or off (repeatable, last one wins): "
                        + ", ".join(TOOL_KEYS))
    p.add_argument(
        "--mcp",
        action="append",
        metavar="LABEL=URL[;auth=TOKEN][;approve=always|never]",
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
    p.add_argument("--ci-memory", choices=("1g", "4g", "16g", "64g"))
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
    p.add_argument("--yes", action="store_true", help="auto-approve local side effects")
    p.add_argument("--auto", action="store_true",
                   help="answer every approval gate without asking: shell calls go to the "
                        "background, every other gate is approved")
    p.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    return p.parse_args(argv)


def _parse_tool(spec: str) -> tuple[str, bool]:
    """One --tool spec: "shell" turns the group on, "shell=off" turns it off."""
    key, _, state = spec.partition("=")
    if key not in TOOL_KEYS:
        raise ValueError(f"--tool expects one of {', '.join(TOOL_KEYS)}, got {key!r}")
    if state and state not in ("on", "off"):
        raise ValueError(f"--tool {key} expects on or off, got {state!r}")
    return key, state != "off"


def _parse_mcp(spec: str) -> McpServer:
    head, *rest = spec.split(";")
    # a ";" inside the url is part of the url; only a known option key separates
    while rest and not rest[0].startswith(("auth=", "approve=")):
        head += ";" + rest.pop(0)
    label, sep, url = head.partition("=")
    if not sep or not label or not url:
        raise ValueError(f"--mcp expects LABEL=URL, got {spec!r}")
    server = McpServer(label=label, url=url)
    for token in rest:
        key, _, value = token.partition("=")
        if key == "auth" and value:
            server.authorization = value
        elif key == "approve" and value in ("always", "never"):
            server.require_approval = value
        else:
            raise ValueError(f"unknown --mcp option {token!r}")
    return server


def _memory_dir(args: argparse.Namespace) -> Path:
    return Path(args.memory_dir).expanduser() if args.memory_dir else default_memory_dir()


def build_settings(args: argparse.Namespace, base: Settings | None = None) -> Settings:
    """Applies argv over base, the saved settings at startup, or over the defaults."""
    s = base if base is not None else Settings()
    if args.model:
        s.model = args.model
    if args.system:
        s.instructions = args.system
    if args.effort:
        s.effort = args.effort
        note = narrow_value_note("effort", s.effort)
        if note:
            ui.warn(note)
    if args.verbosity:
        s.verbosity = args.verbosity
    if args.summary:
        s.summary = args.summary
    if args.reasoning_context:
        s.reasoning_context = args.reasoning_context
        note = narrow_value_note("reasoning_context", s.reasoning_context)
        if note:
            ui.warn(note)
    if args.stall_notice is not None:
        s.stall_notice_seconds = bounded_float(args.stall_notice, 0.0, None, "--stall-notice")
    if args.auto_compact is not None:
        # a fraction of the context window, so 1.0 is the ceiling by definition
        s.auto_compact_threshold = bounded_float(args.auto_compact, 0.0, 1.0, "--auto-compact")
    if args.temperature is not None:
        s.temperature = bounded_float(args.temperature, 0.0, 2.0, "--temperature")
    if args.top_p is not None:
        s.top_p = bounded_float(args.top_p, 0.0, 1.0, "--top-p")
    if args.max_output_tokens is not None:
        s.max_output_tokens = args.max_output_tokens
    if args.service_tier:
        s.service_tier = args.service_tier
        note = narrow_value_note("service_tier", s.service_tier)
        if note:
            ui.warn(note)
    if args.cache_retention:
        s.cache_retention = args.cache_retention
        note = narrow_value_note("cache_retention", s.cache_retention)
        if note:
            ui.warn(note)
    if args.tool_choice:
        s.tool_choice = args.tool_choice
    if args.no_parallel_tools:
        s.parallel_tool_calls = False
    for spec in args.tool or []:
        key, on = _parse_tool(spec)
        if on:
            s.enable_tool(key)  # displaces an API-rival group; the last spec wins
        else:
            s.enabled_tools.discard(key)
    for spec in args.mcp or []:
        s.mcp_servers.append(_parse_mcp(spec))
        s.enable_tool("mcp")
    for store_id in args.vector_store or []:
        s.vector_store_ids.append(store_id)
        s.enable_tool("file_search")
    if args.image_model:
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
    s.web_allowed_domains = args.allow_domain or []
    s.web_blocked_domains = args.block_domain or []
    if args.ci_memory:
        s.ci_memory_limit = args.ci_memory
    s.memory_dir = _memory_dir(args)
    # an explicit --out-dir is taken as given; otherwise the day's folder under the root
    s.out_dir = Path(args.out_dir) if args.out_dir else dated_out_dir(s.memory_dir)
    if args.memory_user:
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


def _warn_model_data(settings: Settings) -> None:
    """An unknown model loses cost estimates and auto-compaction; say so up front."""
    missing = []
    if price_for(settings.model) is None:
        missing.append("costs will not be estimated (no price data)")
    if window_for(settings.model) is None and settings.auto_compact_threshold > 0:
        missing.append("auto-compact is disarmed (no context-window data)")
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


def main(argv: list[str] | None = None) -> None:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.no_color:
        ui.set_color(False)
    try:
        store = saved.Saved(_memory_dir(args))
        base = Settings()
        problems = store.load(base)
        settings = build_settings(args, base)
    except (ValueError, OSError, RuntimeError) as exc:
        # RuntimeError: Path.expanduser on an unknown ~user, via --memory-dir
        ui.error(str(exc))
        sys.exit(2)
    for problem in problems:
        ui.warn(problem)
    store.track(settings)  # this launch's switches stay out of the file
    try:
        client = OpenAI()
    except OpenAIError as exc:
        ui.error(f"{exc} (is OPENAI_API_KEY set?)")
        sys.exit(1)
    try:
        client.models.retrieve(settings.model)  # eager: fail on bad key/model now
    except APIStatusError as exc:
        ui.error(f"cannot use model {settings.model!r}: {exc}")
        if not args.model and "model" in store.values:
            ui.info(f"the model is saved in {store.path}; --model overrides it, and /model or /set reset then saves over it")
        sys.exit(1)
    except APIError as exc:
        ui.error(f"cannot reach the API: {exc}")
        sys.exit(1)
    _warn_model_data(settings)
    _link_output(settings)

    try:
        memory.configure(settings)
    except memory.MemoryBackendError as exc:
        # memory is not optional: a locked or broken store stops startup like a bad key
        ui.error(f"{exc} (memory is required; is another minx holding {settings.memory_dir}?)")
        sys.exit(2)
    # core saves and forgets push the fresh digest straight into the prompt
    memory.set_digest_listener(lambda text: setattr(settings, "memory_digest", text))
    settings.memory_digest = memory.digest()
    builtin_tools.configure(settings.out_dir)  # scripts run there; relative paths resolve there
    if settings.usertools:
        usertools.configure(settings.memory_dir / "tools", settings.auto)

    repl = engine.Repl(
        client, settings, conversation.StatelessState(), conversation.SessionUsage(), saved=store
    )

    if args.prompt:
        try:
            repl.transcript.append(("you", args.prompt))
            engine.run_turn(repl, [content.user_message(args.prompt, [])])
        except KeyboardInterrupt:
            ui.ensure_line_start()
            ui.warn("turn interrupted")
        except Exception as exc:  # a one-shot run must still flush and report
            ui.ensure_line_start()
            ui.error(f"unexpected error: {type(exc).__name__}: {exc}")
        finally:
            memory.flush()
            _report_jobs(settings)
        return

    banner(repl)
    history_path = _init_readline(settings)
    try:
        _repl_loop(repl)
    finally:
        _save_history(history_path)
        memory.flush()
        _report_jobs(settings)
    if repl.usage.calls:
        ui.info("session: " + repl.usage.summary())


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
    if path is None:
        return
    try:
        readline.write_history_file(path)
    except OSError as exc:
        ui.warn(f"input history not saved: {exc}")


def _repl_loop(repl: engine.Repl) -> None:
    while True:
        ui.rule()
        ui.ensure_line_start()
        try:
            line = input(ui.prompt_string())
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
            except Exception as exc:
                # last resort: no command may take the session down
                ui.ensure_line_start()
                ui.error(f"unexpected error: {type(exc).__name__}: {exc}")
            continue
        repl.transcript.append(("you", line))
        items = [content.user_message(line, repl.attachments)]
        repl.attachments = []
        try:
            engine.run_turn(repl, items)
            engine.maybe_auto_compact(repl)
        except KeyboardInterrupt:
            ui.ensure_line_start()
            ui.warn("turn interrupted")
        except Exception as exc:
            # last resort: the REPL must survive any turn
            ui.ensure_line_start()
            ui.error(f"unexpected error: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
