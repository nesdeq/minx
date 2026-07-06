#!/usr/bin/env python3
"""minx: a gold-standard OpenAI Responses API chat harness for the terminal.

Defaults to gpt-5.1. Reads OPENAI_API_KEY from the environment.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    import readline  # noqa: F401  input() gains history and line editing
except ImportError:
    pass

from openai import OpenAI, OpenAIError

import commands
import conversation
import engine
import files
import ui
from settings import (
    CACHE_RETENTIONS,
    EFFORTS,
    IMAGE_BACKGROUNDS,
    IMAGE_FORMATS,
    IMAGE_QUALITIES,
    IMAGE_SIZES,
    McpServer,
    REASONING_CONTEXTS,
    SEARCH_CONTEXT_SIZES,
    SERVICE_TIERS,
    STATE_MODES,
    SUMMARIES,
    Settings,
    TOOL_CHOICES,
    TOOL_KEYS,
    VERBOSITIES,
)


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="minx",
        description="Chat harness exercising the full OpenAI Responses API surface: "
        "streaming, prompt caching, function/custom tools, web search, image "
        "generation, local shell, apply_patch, code interpreter, file search, "
        "remote MCP, and all three conversation state modes.",
    )
    p.add_argument("-m", "--model", help="model id (default gpt-5.1)")
    p.add_argument("-p", "--prompt", help="one-shot prompt: run a single turn and exit")
    p.add_argument("--system", help="replace the default system instructions")
    p.add_argument("--system-file", help="read system instructions from a file")
    p.add_argument("--effort", choices=EFFORTS, help="reasoning effort")
    p.add_argument("--verbosity", choices=VERBOSITIES, help="text verbosity")
    p.add_argument("--summary", choices=SUMMARIES, help="reasoning summary style")
    p.add_argument("--reasoning-context", choices=REASONING_CONTEXTS)
    p.add_argument("--state", choices=STATE_MODES, help="conversation state mode")
    p.add_argument("--temperature", type=float, help="only honored at effort none")
    p.add_argument("--top-p", type=float, help="only honored at effort none")
    p.add_argument("--max-output-tokens", type=int)
    p.add_argument("--service-tier", choices=SERVICE_TIERS)
    p.add_argument("--cache-retention", choices=CACHE_RETENTIONS)
    p.add_argument("--tool-choice", choices=TOOL_CHOICES)
    p.add_argument("--no-parallel-tools", action="store_true")
    p.add_argument("--tool", action="append", choices=TOOL_KEYS, help="enable a tool group")
    p.add_argument("--no-tool", action="append", choices=TOOL_KEYS, help="disable a tool group")
    p.add_argument(
        "--mcp",
        action="append",
        metavar="LABEL=URL[;auth=TOKEN][;approve=never]",
        help="add a remote MCP server (repeatable)",
    )
    p.add_argument("--vector-store", action="append", help="attach a vector store id")
    p.add_argument("--image-model", help="image_generation model override")
    p.add_argument("--image-size", choices=IMAGE_SIZES)
    p.add_argument("--image-quality", choices=IMAGE_QUALITIES)
    p.add_argument("--image-format", choices=IMAGE_FORMATS)
    p.add_argument("--image-background", choices=IMAGE_BACKGROUNDS)
    p.add_argument("--image-fidelity", choices=("low", "high"))
    p.add_argument("--image-partials", type=int, choices=(0, 1, 2, 3))
    p.add_argument("--search-context", choices=SEARCH_CONTEXT_SIZES)
    p.add_argument("--allow-domain", action="append", help="web search domain allowlist")
    p.add_argument("--block-domain", action="append", help="web search domain blocklist")
    p.add_argument("--ci-memory", choices=("1g", "4g", "16g", "64g"))
    p.add_argument("--out-dir", help="directory for images, downloads, logs")
    p.add_argument("--no-reasoning", action="store_true", help="hide reasoning summaries")
    p.add_argument("--log-json", action="store_true", help="log requests/responses as JSONL")
    p.add_argument("-y", "--yes", action="store_true", help="auto-approve local side effects")
    p.add_argument("--no-color", action="store_true")
    return p.parse_args(argv)


def _parse_mcp(spec: str) -> McpServer:
    head, *rest = spec.split(";")
    label, sep, url = head.partition("=")
    if not sep or not label or not url:
        raise ValueError(f"--mcp expects LABEL=URL, got {spec!r}")
    server = McpServer(label=label, url=url)
    for token in rest:
        key, _, value = token.partition("=")
        if key == "auth" and value:
            server.authorization = value
        elif key == "approve" and value:
            server.require_approval = value
        else:
            raise ValueError(f"unknown --mcp option {token!r}")
    return server


def build_settings(args: argparse.Namespace) -> Settings:
    s = Settings()
    if args.model:
        s.model = args.model
    if args.system:
        s.instructions = args.system
    if args.system_file:
        s.instructions = Path(args.system_file).expanduser().read_text(encoding="utf-8")
    if args.effort:
        s.effort = args.effort
    if args.verbosity:
        s.verbosity = args.verbosity
    if args.summary:
        s.summary = args.summary
    if args.reasoning_context:
        s.reasoning_context = args.reasoning_context
    if args.state:
        s.state_mode = args.state
    if args.temperature is not None:
        s.temperature = args.temperature
    if args.top_p is not None:
        s.top_p = args.top_p
    if args.max_output_tokens is not None:
        s.max_output_tokens = args.max_output_tokens
    if args.service_tier:
        s.service_tier = args.service_tier
    if args.cache_retention:
        s.cache_retention = args.cache_retention
    if args.tool_choice:
        s.tool_choice = args.tool_choice
    if args.no_parallel_tools:
        s.parallel_tool_calls = False
    for key in args.tool or []:
        s.enabled_tools.add(key)
    for key in args.no_tool or []:
        s.enabled_tools.discard(key)
    if "code_interpreter" in s.enabled_tools and "shell" in s.enabled_tools:
        # The API rejects requests carrying both (mutually_exclusive_parameters);
        # an explicit code_interpreter request wins over the default-on shell.
        s.enabled_tools.discard("shell")
    for spec in args.mcp or []:
        s.mcp_servers.append(_parse_mcp(spec))
        s.enabled_tools.add("mcp")
    for store_id in args.vector_store or []:
        s.vector_store_ids.append(store_id)
        s.enabled_tools.add("file_search")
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
    if args.image_partials is not None:
        s.image.partial_images = args.image_partials
    if args.search_context:
        s.web_context_size = args.search_context
    s.web_allowed_domains = args.allow_domain or []
    s.web_blocked_domains = args.block_domain or []
    if args.ci_memory:
        s.ci_memory_limit = args.ci_memory
    if args.out_dir:
        s.out_dir = Path(args.out_dir)
    if args.no_reasoning:
        s.show_reasoning = False
    if args.log_json:
        s.log_json = True
    if args.yes:
        s.yes = True
    return s


def banner(repl: engine.Repl) -> None:
    s = repl.settings
    tools = ", ".join(k for k in TOOL_KEYS if k in s.enabled_tools) or "none"
    ui.info(f"minx · {s.model} · state={s.state_mode} · tools: {tools}")
    ui.info(
        f"cache: key={s.cache_key} retention={s.cache_retention} · "
        f"out: {s.out_dir} · /help for commands"
    )


def main(argv: list[str] | None = None) -> None:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.no_color:
        ui.set_color(False)
    try:
        settings = build_settings(args)
    except (ValueError, OSError) as exc:
        ui.error(str(exc))
        sys.exit(2)
    try:
        client = OpenAI()
    except OpenAIError as exc:
        ui.error(f"{exc} (is OPENAI_API_KEY set?)")
        sys.exit(1)

    state = conversation.make_state(settings.state_mode, client)
    repl = engine.Repl(client, settings, state, conversation.SessionUsage())

    if args.prompt:
        repl.transcript.append(("you", args.prompt))
        engine.run_turn(repl, [files.user_message(args.prompt, [])])
        return

    banner(repl)
    while True:
        try:
            line = input("❯ ")
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print()
            continue
        line = line.strip()
        if not line:
            continue
        if line.startswith("/"):
            if not commands.handle(repl, line):
                break
            continue
        repl.transcript.append(("you", line))
        items = [files.user_message(line, repl.attachments)]
        repl.attachments = []
        engine.run_turn(repl, items)

    if repl.usage.calls:
        ui.info("session: " + repl.usage.summary())


if __name__ == "__main__":
    main()
