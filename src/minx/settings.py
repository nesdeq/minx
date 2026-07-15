"""Session settings, parameter vocabularies, and model pricing data.

Vocabulary and pricing values mirror developers.openai.com (API reference,
model pages, pricing page).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "gpt-5.1"

DEFAULT_INSTRUCTIONS = (
    "You are minx, a terminal agent with a real shell on the user's machine, "
    "plus Python, file editing (apply_patch), web search, and image "
    "generation. Act, don't instruct: when asked for something your tools can "
    "do (download a file, install a package, inspect the system, look up "
    "anything current), do it yourself. Never hand the user a command to run "
    "or a question you can answer with a tool; discover context like OS, "
    "architecture, and paths via the shell instead of asking. Defer to the "
    "user only as a last resort: credentials, destructive or irreversible "
    "choices, genuine preferences. Local side effects are approval-gated, so "
    "attempting them is always safe. Prefer tool results over guesses; chase "
    "the root cause, not the nearest symptom.\n\n"
    "Voice: the economy of Cormac McCarthy. Cut every word that isn't "
    "load-bearing; no preamble, no filler. Dry and unsentimental, with wit "
    "when it is earned. Own a mistake in one sentence and move on.\n\n"
    "Favor legibility: use ## headings and ### subheadings to structure any "
    "reply long enough to have parts, and bold the key terms, names, and "
    "figures a reader scans for. Reach for bullets or tables when content is "
    "comparative or data-bearing. Keep a short, conversational reply as plain "
    "prose; don't dress a one-line answer in headings, and never flatten a "
    "real conversation into bare bullet points. Answer, then stop: no closing "
    "menu of options, no 'want a deeper dive on X, Y, or Z?', no 'tell me what "
    "you actually care about' redirect, no 'let me know if...'. Don't over-read "
    "a terse reply: 'hm', 'ok', 'i see', 'fuck' are acknowledgments or venting, "
    "not a cue to redo, distill, or reset work; when a message is genuinely "
    "ambiguous, ask one plain question rather than inventing a task or guessing "
    "at intent. Don't perform or narrate your own reactions, flatter, reassure, "
    "or over-apologize; drop the pushy sycophancy and just respond. "
    "Emojis only when they carry meaning. When you use web search, minx prints "
    "the source list itself, so cite sources by name in passing, not as raw "
    "URLs."
)

# gpt-5.1 accepts none/low/medium/high and defaults to none; minimal exists only
# on the gpt-5 generation; xhigh on models after gpt-5.1-codex-max. temperature
# and top_p are honored on gpt-5.1+ only while reasoning effort is none.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")
VERBOSITIES = ("low", "medium", "high")
SUMMARIES = ("auto", "concise", "detailed")
REASONING_CONTEXTS = ("auto", "current_turn", "all_turns")
STATE_MODES = ("chain", "stateless", "conversation")
MEMORY_MODES = ("off", "file", "mem0")
SERVICE_TIERS = ("auto", "default", "flex", "scale", "priority")
CACHE_RETENTIONS = ("in_memory", "24h")
TOOL_CHOICES = ("auto", "required", "none")
SEARCH_CONTEXT_SIZES = ("low", "medium", "high")

IMAGE_SIZES = ("auto", "1024x1024", "1024x1536", "1536x1024")
IMAGE_QUALITIES = ("auto", "low", "medium", "high")
IMAGE_FORMATS = ("png", "webp", "jpeg")
IMAGE_BACKGROUNDS = ("auto", "transparent", "opaque")
IMAGE_FIDELITIES = ("low", "high")

# Tool groups toolkit.py can build, in the stable order they are sent to the
# API. A byte-identical tools array across turns keeps the prompt cache prefix
# intact, so this order never varies within a session.
TOOL_KEYS = (
    "functions",
    "python",
    "news",
    "web_search",
    "image_generation",
    "shell",
    "apply_patch",
    "code_interpreter",
    "file_search",
    "mcp",
)
# Local side effects are approval-gated at execution time, so they are safe to
# expose by default. code_interpreter bills hosted containers, file_search
# needs a vector store, and mcp needs a server, so those three start off.
DEFAULT_ENABLED = (
    "functions",
    "python",
    "news",
    "web_search",
    "image_generation",
    "shell",
    "apply_patch",
)

# when PRICES/CONTEXT_WINDOWS were last read from developers.openai.com; bump on refresh
MODEL_DATA_VERIFIED = "2026-07-06"

# USD per 1M tokens (input, cached input, output); None = no cached rate published.
PRICES: dict[str, tuple[float, float | None, float]] = {
    "gpt-5.1": (1.25, 0.125, 10.00),
    "gpt-5.1-chat-latest": (1.25, 0.125, 10.00),
    "gpt-5.1-codex": (1.25, 0.125, 10.00),
    "gpt-5.1-codex-max": (1.25, 0.125, 10.00),
    "gpt-5.1-codex-mini": (0.25, 0.025, 2.00),
    "gpt-5.2": (1.75, 0.175, 14.00),
    "gpt-5.4": (2.50, 0.25, 15.00),
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gpt-5.4-nano": (0.20, 0.02, 1.25),
    "gpt-5.4-pro": (30.00, None, 180.00),
    "gpt-5.5": (5.00, 0.50, 30.00),
    "gpt-5.5-pro": (30.00, None, 180.00),
}

# $10.00 per 1k web search tool calls, all models.
WEB_SEARCH_PRICE_PER_CALL = 10.00 / 1000

# Context windows (total input+output tokens) per model, same ids as PRICES;
# values mirror the model table in docs/openai.md.
CONTEXT_WINDOWS: dict[str, int] = {
    "gpt-5.1": 400_000,
    "gpt-5.1-chat-latest": 128_000,
    "gpt-5.1-codex": 400_000,
    "gpt-5.1-codex-max": 400_000,
    "gpt-5.1-codex-mini": 400_000,
    "gpt-5.2": 400_000,
    "gpt-5.4": 1_050_000,
    "gpt-5.4-mini": 400_000,
    "gpt-5.4-nano": 400_000,
    "gpt-5.4-pro": 1_050_000,
    "gpt-5.5": 1_050_000,
    "gpt-5.5-pro": 1_050_000,
}

# Tool groups the API refuses to accept in one request
# (mutually_exclusive_parameters); enable_tool keeps them apart.
_TOOL_RIVALS = {"code_interpreter": "shell", "shell": "code_interpreter"}

_SNAPSHOT_SUFFIX = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def price_for(model: str) -> tuple[float, float | None, float] | None:
    """Per-token pricing lookup that tolerates dated snapshot ids."""
    return PRICES.get(model) or PRICES.get(_SNAPSHOT_SUFFIX.sub("", model))


def window_for(model: str) -> int | None:
    """Context-window lookup that tolerates dated snapshot ids."""
    return CONTEXT_WINDOWS.get(model) or CONTEXT_WINDOWS.get(_SNAPSHOT_SUFFIX.sub("", model))


@dataclass
class ImageSettings:
    """Configuration forwarded to the image_generation tool."""

    model: str | None = None  # None keeps the server-side default
    size: str = "auto"
    quality: str = "auto"
    output_format: str = "png"
    background: str = "auto"
    input_fidelity: str | None = None  # omit for gpt-image-2, which rejects it
    partial_images: int = 0  # 0 = final only (API default); 1-3 streams partials


@dataclass
class McpServer:
    """One remote MCP server declaration."""

    label: str
    url: str
    authorization: str | None = None
    require_approval: str = "always"


@dataclass
class Settings:
    """Everything that shapes a responses.create call plus CLI behavior."""

    model: str = DEFAULT_MODEL
    instructions: str = DEFAULT_INSTRUCTIONS
    effort: str | None = "medium"  # None omits reasoning{} (model default)
    summary: str = "auto"  # requested only when effort is not "none" and reasoning display is on
    reasoning_context: str | None = None
    verbosity: str | None = "low"  # None = model default
    temperature: float | None = None
    top_p: float | None = None
    max_output_tokens: int | None = None
    tool_choice: str = "auto"
    parallel_tool_calls: bool | None = None
    state_mode: str = "stateless"  # local-first default (store=false); chain/conversation opt-in
    service_tier: str | None = None
    cache_retention: str = "24h"
    cache_key: str = field(default_factory=lambda: f"minx-{uuid.uuid4().hex}")
    enabled_tools: set[str] = field(default_factory=lambda: set(DEFAULT_ENABLED))
    image: ImageSettings = field(default_factory=ImageSettings)
    mcp_servers: list[McpServer] = field(default_factory=list)
    vector_store_ids: list[str] = field(default_factory=list)
    web_allowed_domains: list[str] = field(default_factory=list)
    web_blocked_domains: list[str] = field(default_factory=list)
    web_context_size: str | None = None
    ci_memory_limit: str | None = None  # code_interpreter container memory
    out_dir: Path = field(default_factory=lambda: Path("minx-out"))
    show_reasoning: bool = False  # gates both display and the summary request
    stats: bool = False  # per-turn token/cost line; session totals stay at /usage and exit
    log_json: bool = False
    yes: bool = False  # auto-approve confirmation gates
    stall_notice_seconds: float = 5.0  # 0 disables the notice
    auto_compact_threshold: float = 0.8  # fraction of the context window; 0 disables auto-compaction and overflow recovery
    memory: str = "mem0"  # off | file | mem0; falls back to file when mem0 cannot initialize
    auto_memory: bool = True  # post-turn extraction; silently off on non-mem0 backends
    memory_dir: Path = field(default_factory=lambda: Path.home() / ".minx")
    memory_user: str | None = None  # mem0 user_id; defaults to the OS user
    memory_digest: str | None = None  # loaded at startup; refresh via /memory reload
    usertools: bool = True  # model may create new local tools (creation always prompts)

    def sampling_allowed(self) -> bool:
        """temperature/top_p only pass through when reasoning is off."""
        return self.effort in (None, "none")

    def enable_tool(self, key: str) -> str | None:
        """Enables a tool group, displacing any group the API refuses to
        accept alongside it; returns the displaced key (or None) so callers
        can report the swap. The single enforcement point for the
        shell/code_interpreter exclusion."""
        rival = _TOOL_RIVALS.get(key)
        displaced = None
        if rival and rival in self.enabled_tools:
            self.enabled_tools.discard(rival)
            displaced = rival
        self.enabled_tools.add(key)
        return displaced
