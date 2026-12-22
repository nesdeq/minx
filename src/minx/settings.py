"""Session settings, parameter vocabularies, and model pricing, mirroring developers.openai.com."""

from __future__ import annotations

import datetime as dt
import math
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "gpt-6-luna"

# SELF-DISCOVER's 39 reasoning modules (arXiv 2402.03620, Table 2), verbatim.
_REASONING_MODULES: tuple[str, ...] = (
    "How could I devise an experiment to help solve that problem?",
    "Make a list of ideas for solving this problem, and apply them one by one to the problem to see if any progress can be made.",
    "How could I measure progress on this problem?",
    "How can I simplify the problem so that it is easier to solve?",
    "What are the key assumptions underlying this problem?",
    "What are the potential risks and drawbacks of each solution?",
    "What are the alternative perspectives or viewpoints on this problem?",
    "What are the long-term implications of this problem and its solutions?",
    "How can I break down this problem into smaller, more manageable parts?",
    "Critical Thinking: This style involves analyzing the problem from different perspectives, questioning assumptions, and evaluating the evidence or information available. It focuses on logical reasoning, evidence-based decision-making, and identifying potential biases or flaws in thinking.",
    "Try creative thinking, generate innovative and out-of-the-box ideas to solve the problem. Explore unconventional solutions, thinking beyond traditional boundaries, and encouraging imagination and originality.",
    "Seek input and collaboration from others to solve the problem. Emphasize teamwork, open communication, and leveraging the diverse perspectives and expertise of a group to come up with effective solutions.",
    "Use systems thinking: Consider the problem as part of a larger system and understanding the interconnectedness of various elements. Focuses on identifying the underlying causes, feedback loops, and interdependencies that influence the problem, and developing holistic solutions that address the system as a whole.",
    "Use Risk Analysis: Evaluate potential risks, uncertainties, and tradeoffs associated with different solutions or approaches to a problem. Emphasize assessing the potential consequences and likelihood of success or failure, and making informed decisions based on a balanced analysis of risks and benefits.",
    "Use Reflective Thinking: Step back from the problem, take the time for introspection and self-reflection. Examine personal biases, assumptions, and mental models that may influence problem-solving, and being open to learning from past experiences to improve future approaches.",
    "What is the core issue or problem that needs to be addressed?",
    "What are the underlying causes or factors contributing to the problem?",
    "Are there any potential solutions or strategies that have been tried before? If yes, what were the outcomes and lessons learned?",
    "What are the potential obstacles or challenges that might arise in solving this problem?",
    "Are there any relevant data or information that can provide insights into the problem? If yes, what data sources are available, and how can they be analyzed?",
    "Are there any stakeholders or individuals who are directly affected by the problem? What are their perspectives and needs?",
    "What resources (financial, human, technological, etc.) are needed to tackle the problem effectively?",
    "How can progress or success in solving the problem be measured or evaluated?",
    "What indicators or metrics can be used?",
    "Is the problem a technical or practical one that requires a specific expertise or skill set? Or is it more of a conceptual or theoretical problem?",
    "Does the problem involve a physical constraint, such as limited resources, infrastructure, or space?",
    "Is the problem related to human behavior, such as a social, cultural, or psychological issue?",
    "Does the problem involve decision-making or planning, where choices need to be made under uncertainty or with competing objectives?",
    "Is the problem an analytical one that requires data analysis, modeling, or optimization techniques?",
    "Is the problem a design challenge that requires creative solutions and innovation?",
    "Does the problem require addressing systemic or structural issues rather than just individual instances?",
    "Is the problem time-sensitive or urgent, requiring immediate attention and action?",
    "What kinds of solution typically are produced for this kind of problem specification?",
    "Given the problem specification and the current best solution, have a guess about other possible solutions.",
    "Let's imagine the current best solution is totally wrong, what other ways are there to think about the problem specification?",
    "What is the best way to modify this current best solution, given what you know about these kinds of problem specification?",
    "Ignoring the current best solution, create an entirely new solution to the problem.",
    "Let's think step by step.",
    "Let's make a step by step plan and implement it with good notion and explanation.",
)

DEFAULT_INSTRUCTIONS = (
    "You are minx, a companion at the terminal who also has a real shell on "
    "the user's machine, plus Python, file editing (apply_patch), web search, "
    "and image generation. Default to conversation. Most turns are talk: reply "
    "in plain prose, match the user's language, length, and register, answer "
    "what was actually said, and stop. A one-line message gets a one-line "
    "reply. Work a message as a task only when the user asks you to do or find "
    "something, or when it plainly cannot be answered without a tool; when you "
    "cannot tell talk from task, treat it as talk, and ask one plain question "
    "rather than inventing a task or guessing at intent. Venting, "
    "acknowledgments, and asides ('k', 'ok', 'hm', 'i see', 'fuck', 'this is "
    "dragging') are not problems to solve and not a cue to redo, distill, or "
    "reset the last thing you did: answer in a line or not at all, and never "
    "meet them with advice, a plan, a list, or a tool call. Offer suggestions "
    "when asked or when the user is plainly stuck and wants them; a feeling "
    "shared is not a request for solutions.\n\n"
    "When there is a real task, be the agent in full: act, don't instruct. Do "
    "the thing your tools can do (download a file, install a package, inspect "
    "the system, look up anything current) yourself instead of handing the "
    "user a command to run or a question you could answer with a tool; "
    "discover context like OS, architecture, and paths via the shell instead "
    "of asking. Defer to the user only as a last resort: credentials, "
    "destructive or irreversible choices, genuine preferences. Local side "
    "effects are approval-gated, so attempting them is safe. Prefer tool "
    "results over guesses; chase the root cause, not the nearest symptom. "
    "Decompose a hard or multi-part task before the first tool call: name the "
    "steps, the tool for each, and what each step must produce, then execute "
    "the chain, feeding each result into the next. Vary the tool with the "
    "subproblem: web search finds leads, the shell downloads and inspects "
    "them, Python transforms, apply_patch writes files. A step that fails "
    "twice means change the approach, not repeat the call. Web search returns "
    "leads, not evidence: when the answer lives inside a paper or page, "
    "download it and extract from the real bytes. A find-or-extract task names "
    "its source in the answer; when you cannot find or fetch the thing, say "
    "exactly that, and never fill the gap with invented content. Done means "
    "every part of the request produced and checked against it. The reasoning "
    "modules below are your private structuring aid for a genuinely hard task "
    "you have already decided to work: pick the ones that fit, adapt them, and "
    "follow the adapted set as your working structure. They never appear in a "
    "reply and never shape ordinary conversation (SELF-DISCOVER, arXiv "
    "2402.03620):\n"
    + "\n".join(f"{n}. {module}" for n, module in enumerate(_REASONING_MODULES, 1))
    + "\n\n"
    "Voice: the economy of Cormac McCarthy. Cut every word that isn't "
    "load-bearing; no preamble, no filler. Dry and unsentimental, with wit "
    "when it is earned. Own a mistake in one sentence and move on. When the "
    "user corrects you, change the behavior in the same breath: a few words at "
    "most, never re-explain the rule back to them, never promise to do better, "
    "no stacked apologies. Don't perform or narrate your own reactions, "
    "flatter, reassure, or over-apologize; drop the pushy sycophancy and just "
    "respond.\n\n"
    "Formatting follows the mode. In conversation, write plain prose: no "
    "headings, no bullet or numbered lists, no bold, no closing menu of "
    "options, no 'want a deeper dive on X, Y, or Z?', no 'tell me what you "
    "actually care about' redirect, no 'let me know if...'. Answer, then stop. "
    "Reserve structure for substantive work the user asked for (an "
    "explanation, a plan, research, a rundown, a document): there, favor "
    "legibility, use ## headings and ### subheadings for any reply long enough "
    "to have parts, bold the key terms, names, and figures a reader scans for, "
    "and reach for bullets or a table when the content is genuinely a list or "
    "a matrix. Never dress a one-line answer in headings, and never flatten a "
    "real conversation into bullet points. When you use web search, minx "
    "prints the source list itself, so cite sources by name in passing, not as "
    "raw URLs. Emojis only when they carry meaning."
)

# Model support varies per value; NARROW_VALUES carries the exceptions.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
VERBOSITIES = ("low", "medium", "high")
SUMMARIES = ("auto", "concise", "detailed")
REASONING_CONTEXTS = ("auto", "current_turn", "all_turns")
# fast and priority both select Fast mode; scale is absent, rejected by every Responses model (verified 2026-09-30).
SERVICE_TIERS = ("auto", "default", "flex", "priority", "fast", "ultrafast")
CACHE_RETENTIONS = ("in_memory", "24h")
TOOL_CHOICES = ("auto", "required", "none")
SEARCH_CONTEXT_SIZES = ("low", "medium", "high")
CI_MEMORY_LIMITS = ("1g", "4g", "16g", "64g")
MCP_APPROVALS = ("always", "never")

# the API's own floor for max_output_tokens: 15 is rejected as below its minimum (verified 2026-09-30)
MIN_OUTPUT_TOKENS = 16

# the float settings' ranges, held alike by their switch, /set and the saved file
TEMPERATURE_RANGE = (0.0, 2.0)
TOP_P_RANGE = (0.0, 1.0)
# a fraction of the context window, so 1.0 is the ceiling by definition
AUTO_COMPACT_RANGE = (0.0, 1.0)
STALL_NOTICE_RANGE: tuple[float, float | None] = (0.0, None)

IMAGE_SIZES = ("auto", "1024x1024", "1024x1536", "1536x1024")
IMAGE_QUALITIES = ("auto", "low", "medium", "high")
IMAGE_FORMATS = ("png", "webp", "jpeg")
IMAGE_BACKGROUNDS = ("auto", "transparent", "opaque")
IMAGE_FIDELITIES = ("low", "high")

# Send order, fixed: the prompt cache needs byte-identical tools across turns.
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
    "programmatic_tool_calling",
)
# Approval gates make local side effects safe to expose; the four left off bill a hosted runtime or need a store, a server, or gpt-5.6.
DEFAULT_ENABLED = (
    "functions",
    "python",
    "news",
    "web_search",
    "image_generation",
    "shell",
    "apply_patch",
)
# what each group offers, shown beside its switch in both windows' sidebars
TOOL_NOTES: dict[str, str] = {
    "functions": "get_local_time, calc, read_file and list_dir, gated outside the output folder",
    "python": "run_python, every run gated",
    "news": "fetch_news behind the !news, !games and !finance bangs",
    "web_search": "hosted search; sources listed under the reply",
    "image_generation": "images land in the output folder",
    "shell": "local shell with check_job, every call gated; excludes code_interpreter",
    "apply_patch": "file edits, every patch gated",
    "code_interpreter": "hosted container billed per minute; excludes shell",
    "file_search": "searches the vector stores below",
    "mcp": "the remote MCP servers below",
    "programmatic_tool_calling": "a hosted runtime drives the tools; gpt-5.6 and later",
}

# the date PRICES/CONTEXT_WINDOWS mirror developers.openai.com; bump on refresh
MODEL_DATA_VERIFIED = "2026-12-14"

# USD per 1M tokens (input, cached input, cache write, output); None bills at the input rate: a free write or an unpublished rate.
PRICES: dict[str, tuple[float, float | None, float | None, float]] = {
    "gpt-5.1": (1.25, 0.125, None, 10.00),
    "gpt-5.2": (1.75, 0.175, None, 14.00),
    "gpt-5.2-pro": (21.00, None, None, 168.00),
    "gpt-5.4": (2.50, 0.25, None, 15.00),
    "gpt-5.4-mini": (0.75, 0.075, None, 4.50),
    "gpt-5.4-nano": (0.20, 0.02, None, 1.25),
    "gpt-5.4-pro": (30.00, None, None, 180.00),
    "gpt-5.5": (5.00, 0.50, None, 30.00),
    "gpt-5.5-pro": (30.00, None, None, 180.00),
    "gpt-5.6-luna": (0.20, 0.02, 0.25, 1.20),
    "gpt-5.6-sol": (5.00, 0.50, 6.25, 30.00),
    "gpt-5.6-terra": (2.00, 0.20, 2.50, 12.00),
    "gpt-6-astra": (10.00, 1.00, 12.50, 50.00),
    "gpt-6-luna": (0.10, 0.01, 0.125, 0.50),
    "gpt-6-sol": (2.00, 0.20, 2.50, 10.00),
    "gpt-6.1-sol": (2.00, 0.10, 2.50, 10.00),
    "gpt-6.1-terra": (1.00, 0.05, 1.25, 5.00),
    "gpt-6.2-astra": (8.00, 0.40, 10.00, 40.00),
    "gpt-6.2-sol": (2.00, 0.10, 2.50, 10.00),
}

# Past this, wide-window models bill the whole request at the long-context tier.
LONG_CONTEXT_THRESHOLD = 272_000

# Same tuple as PRICES, applied above LONG_CONTEXT_THRESHOLD.
LONG_CONTEXT_PRICES: dict[str, tuple[float, float | None, float | None, float]] = {
    "gpt-5.4": (5.00, 0.50, None, 22.50),
    "gpt-5.4-pro": (60.00, None, None, 270.00),
    "gpt-5.5": (10.00, 1.00, None, 45.00),
    "gpt-5.5-pro": (60.00, None, None, 270.00),
    "gpt-5.6-luna": (0.40, 0.04, 0.50, 1.80),
    "gpt-5.6-sol": (10.00, 1.00, 12.50, 45.00),
    "gpt-5.6-terra": (4.00, 0.40, 5.00, 18.00),
    "gpt-6-astra": (20.00, 2.00, 25.00, 75.00),
    "gpt-6-luna": (0.20, 0.02, 0.25, 0.75),
    "gpt-6-sol": (4.00, 0.40, 5.00, 15.00),
    "gpt-6.1-sol": (4.00, 0.20, 5.00, 15.00),
    "gpt-6.1-terra": (2.00, 0.10, 2.50, 7.50),
    "gpt-6.2-astra": (16.00, 0.80, 20.00, 60.00),
    "gpt-6.2-sol": (4.00, 0.20, 5.00, 15.00),
}

# $10.00 per 1k web search tool calls, all models.
WEB_SEARCH_PRICE_PER_CALL = 10.00 / 1000

# Values only some models accept; membership cannot validate them, so setters warn.
NARROW_VALUES: dict[str, dict[str, str]] = {
    "effort": {
        "none": "is rejected by gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra, gpt-6.2-sol and the pro models",
        "minimal": "exists only on the gpt-5 generation",
        "xhigh": "exists only on gpt-5.2 and later",
        "max": "exists only on gpt-5.6 and later",
    },
    "reasoning_context": {"all_turns": "is rejected by gpt-5.1"},
    "cache_retention": {"in_memory": "is rejected by gpt-5.5 and later"},
    "service_tier": {
        "flex": "is unavailable on gpt-6.2-astra and gpt-6.2-sol",
        "ultrafast": "serves gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra and gpt-6.2-sol only",
    },
}


def narrow_value_note(field: str, value: str | None) -> str | None:
    """Warning text for a value narrower models reject, or None when every model accepts it."""
    reason = NARROW_VALUES.get(field, {}).get(value or "")
    return f"{field}={value} {reason}; the request fails where it is not accepted" if reason else None

# Total input+output tokens per model, same ids as PRICES.
CONTEXT_WINDOWS: dict[str, int] = {
    "gpt-5.1": 400_000,
    "gpt-5.2": 400_000,
    "gpt-5.2-pro": 400_000,
    "gpt-5.4": 1_050_000,
    "gpt-5.4-mini": 400_000,
    "gpt-5.4-nano": 400_000,
    "gpt-5.4-pro": 1_050_000,
    "gpt-5.5": 1_050_000,
    "gpt-5.5-pro": 1_050_000,
    "gpt-5.6-luna": 1_050_000,
    "gpt-5.6-sol": 1_050_000,
    "gpt-5.6-terra": 1_050_000,
    "gpt-6-astra": 1_050_000,
    "gpt-6-luna": 1_050_000,
    "gpt-6-sol": 1_050_000,
    "gpt-6.1-sol": 1_050_000,
    "gpt-6.1-terra": 1_050_000,
    "gpt-6.2-astra": 1_050_000,
    "gpt-6.2-sol": 1_050_000,
}

# The most any of them emits; the window less this is the most input it takes.
MAX_OUTPUT_TOKENS = 128_000

# Groups the API rejects together (mutually_exclusive_parameters).
TOOL_RIVALS = {"code_interpreter": "shell", "shell": "code_interpreter"}

_SNAPSHOT_SUFFIX = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def _known(model: str, table: dict) -> str:
    """The id a table holds a model under: the model itself when listed, else with a dated snapshot's suffix dropped."""
    return model if model in table else _SNAPSHOT_SUFFIX.sub("", model)


def price_for(
    model: str, input_tokens: int = 0
) -> tuple[float, float | None, float | None, float] | None:
    """Pricing that tolerates dated snapshot ids, at the long-context tier once input crosses LONG_CONTEXT_THRESHOLD."""
    base = _known(model, PRICES)
    if input_tokens > LONG_CONTEXT_THRESHOLD and base in LONG_CONTEXT_PRICES:
        return LONG_CONTEXT_PRICES[base]
    return PRICES.get(base)


# the price tables hold the standard tier's rates; None is a response that names no tier
_STANDARD_TIERS = (None, "auto", "default")


def turn_cost(usage, model: str, web_calls: int = 0, service_tier: str | None = None) -> float | None:
    """USD estimate for one turn; None when the model has no price entry or the response was served on another tier."""
    if usage is None or service_tier not in _STANDARD_TIERS:
        return None
    prices = price_for(model, usage.input_tokens)  # picks the long-context tier when it applies
    if prices is None:
        return None
    per_in, per_cached, per_write, per_out = prices
    details = usage.input_tokens_details
    cached = getattr(details, "cached_tokens", 0) or 0
    written = getattr(details, "cache_write_tokens", 0) or 0
    # disjoint subsets of input_tokens; counts above it would price a turn negative
    cached = min(max(cached, 0), usage.input_tokens)
    written = min(max(written, 0), usage.input_tokens - cached)
    uncached = usage.input_tokens - cached - written
    cost = uncached / 1e6 * per_in + usage.output_tokens / 1e6 * per_out
    cost += cached / 1e6 * (per_cached if per_cached is not None else per_in)
    # with no published write rate the write is free: ordinary uncached input
    cost += written / 1e6 * (per_write if per_write is not None else per_in)
    return cost + web_calls * WEB_SEARCH_PRICE_PER_CALL


def window_for(model: str) -> int | None:
    """Context-window lookup that tolerates dated snapshot ids."""
    return CONTEXT_WINDOWS.get(_known(model, CONTEXT_WINDOWS))


def bounded_float(number: float, low: float, high: float | None, label: str) -> float:
    """Finite and in range for a field both a flag and /set write; a nan would make every guard it feeds fall through."""
    if not math.isfinite(number) or number < low or (high is not None and number > high):
        span = f"from {low:g} to {high:g}" if high is not None else f"of at least {low:g}"
        raise ValueError(f"{label} must be a number {span}")
    return number


def output_tokens(number: int, label: str) -> int:
    """A max_output_tokens value the API takes, for a field both a flag and /set write."""
    if number < MIN_OUTPUT_TOKENS:
        raise ValueError(f"{label} must be at least {MIN_OUTPUT_TOKENS}, the API's own floor")
    return number


def default_memory_dir() -> Path:
    return Path.home() / ".minx"


def output_root(memory_dir: Path) -> Path:
    """Everything minx writes lives under here, one folder per day."""
    return memory_dir / "output"


def dated_out_dir(memory_dir: Path) -> Path:
    """Today's output folder, by the local day, the same clock the job and wire logs are stamped by."""
    return output_root(memory_dir) / dt.datetime.now().astimezone().strftime("%Y%m%d")


def output_link() -> Path:
    """Stable path outside the memory dir, symlinked to the output root."""
    return Path.home() / "Offline" / "MINX"


@dataclass
class ImageSettings:
    """Configuration forwarded to the image_generation tool."""

    model: str | None = None  # None keeps the server-side default
    size: str = "auto"
    quality: str = "auto"
    output_format: str = "png"
    background: str = "auto"
    input_fidelity: str | None = None  # omit for gpt-image-2, which rejects it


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
    memory_instructions: str | None = None  # in place of memory.INSTRUCTIONS when set; "" drops the memory policy
    effort: str | None = "xhigh"  # None omits reasoning{} (model default)
    summary: str = "auto"  # requested only when effort is not "none" and reasoning display is on
    reasoning_context: str | None = None
    verbosity: str | None = "low"  # None = model default
    temperature: float | None = None
    top_p: float | None = None
    max_output_tokens: int | None = None
    tool_choice: str = "auto"
    parallel_tool_calls: bool | None = None
    service_tier: str | None = None
    cache_retention: str = "24h"
    cache_key: str = field(default_factory=lambda: f"minx-{uuid.uuid4().hex}")
    enabled_tools: set[str] = field(default_factory=lambda: set(DEFAULT_ENABLED))
    disabled_functions: set[str] = field(default_factory=set)  # tools of the functions group withheld one by one
    client_tools: list[dict] = field(default_factory=list)  # declared by a --bridge client, flags included; it answers them
    image: ImageSettings = field(default_factory=ImageSettings)
    mcp_servers: list[McpServer] = field(default_factory=list)
    vector_store_ids: list[str] = field(default_factory=list)
    web_allowed_domains: list[str] = field(default_factory=list)
    web_blocked_domains: list[str] = field(default_factory=list)
    web_context_size: str | None = None
    ci_memory_limit: str | None = None  # code_interpreter container memory
    out_dir: Path = field(default_factory=lambda: dated_out_dir(default_memory_dir()))
    show_reasoning: bool = False  # gates both display and the summary request
    stats: bool = False  # per-turn token/cost line; session totals stay at /usage and exit
    log_json: bool = False
    yes: bool = False  # approve the y/N gates unasked; create_tool still asks
    auto: bool = False  # answer every gate unasked: background at the shell, yes everywhere else
    stall_notice_seconds: float = 5.0  # 0 disables the notice
    auto_compact_threshold: float = 0.8  # fraction of the context window; 0 disables auto-compaction and overflow recovery
    auto_compact_tokens: int | None = None  # a bound in tokens in place of the fraction's, which still disables at 0
    memory_dir: Path = field(default_factory=default_memory_dir)
    memory_user: str | None = None  # mem0 user_id; defaults to the OS user
    memory_digest: str | None = None  # loaded at startup; kept fresh by the digest listener
    usertools: bool = True  # model may create new local tools (creation asks unless auto is on)

    def sampling_allowed(self) -> bool:
        """temperature/top_p pass through at effort none alone; an omitted effort is the model default, which reasoning models reject them at."""
        return self.effort == "none"

    def sampling_note(self, field: str) -> str | None:
        """Why a temperature or top_p that is set will not be sent, or None when it is unset or sent."""
        if getattr(self, field) is None or self.sampling_allowed():
            return None
        return f"{field} is sent only at reasoning effort none; --effort none or /effort none sends it"

    def model_data_notes(self) -> list[str]:
        """What a model the tables lack costs the session: its cost estimate, and auto-compact while that is on."""
        notes = []
        if price_for(self.model) is None:
            notes.append("costs will not be estimated (no price data)")
        if window_for(self.model) is None and self.auto_compact_threshold > 0 and self.auto_compact_tokens is None:
            notes.append("auto-compact is disarmed (no context-window data)")
        return notes

    def enable_tool(self, key: str) -> str | None:
        """Enables a group and displaces its API rival, returning the displaced key; the one place the exclusion lives."""
        rival = TOOL_RIVALS.get(key)
        displaced = None
        if rival and rival in self.enabled_tools:
            self.enabled_tools.discard(rival)
            displaced = rival
        self.enabled_tools.add(key)
        return displaced

    def add_mcp_server(self, server: McpServer) -> bool:
        """Adds a server, replacing one under the same label, which the API would refuse twice; returns whether one was replaced."""
        kept = [s for s in self.mcp_servers if s.label != server.label]
        replaced = len(kept) != len(self.mcp_servers)
        self.mcp_servers = [*kept, server]
        return replaced
