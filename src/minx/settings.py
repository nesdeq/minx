"""Session settings, parameter vocabularies, and model pricing data.

Vocabulary and pricing values mirror developers.openai.com (API reference,
model pages, pricing page).
"""

from __future__ import annotations

import datetime as dt
import math
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "gpt-5.6-luna"

# SELF-DISCOVER's 39 reasoning modules (arXiv 2402.03620, Table 2), verbatim;
# joined into DEFAULT_INSTRUCTIONS as the task-decomposition vocabulary.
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

# gpt-5.1 accepts none/low/medium/high and defaults to none; minimal exists only
# on the gpt-5 generation; xhigh on models after gpt-5.1-codex-max; max on the
# gpt-5.6 family. temperature and top_p are honored on gpt-5.1+ only while
# reasoning effort is none.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
VERBOSITIES = ("low", "medium", "high")
SUMMARIES = ("auto", "concise", "detailed")
REASONING_CONTEXTS = ("auto", "current_turn", "all_turns")
# priority is the former name of fast and still serves it; scale is separate quota
SERVICE_TIERS = ("auto", "default", "flex", "scale", "priority", "fast")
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
    "programmatic_tool_calling",
)
# Local side effects are approval-gated at execution time, so they are safe to
# expose by default. code_interpreter bills hosted containers, file_search
# needs a vector store, mcp needs a server, and programmatic_tool_calling bills
# a hosted runtime and needs gpt-5.6, so those four start off.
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
MODEL_DATA_VERIFIED = "2026-07-31"

# USD per 1M tokens (input, cached input, cache write, output); None = no rate
# published. Writing the cache is free before the gpt-5.6 family, which bills it
# at 1.25x uncached input instead of the plain input rate.
PRICES: dict[str, tuple[float, float | None, float | None, float]] = {
    "gpt-5.1": (1.25, 0.125, None, 10.00),
    "gpt-5.1-chat-latest": (1.25, 0.125, None, 10.00),
    "gpt-5.1-codex": (1.25, 0.125, None, 10.00),
    "gpt-5.1-codex-max": (1.25, 0.125, None, 10.00),
    "gpt-5.1-codex-mini": (0.25, 0.025, None, 2.00),
    "gpt-5.2": (1.75, 0.175, None, 14.00),
    "gpt-5.4": (2.50, 0.25, None, 15.00),
    "gpt-5.4-mini": (0.75, 0.075, None, 4.50),
    "gpt-5.4-nano": (0.20, 0.02, None, 1.25),
    "gpt-5.4-pro": (30.00, None, None, 180.00),
    "gpt-5.5": (5.00, 0.50, None, 30.00),
    "gpt-5.5-pro": (30.00, None, None, 180.00),
    "gpt-5.6-luna": (0.20, 0.02, 0.25, 1.20),
    "gpt-5.6-sol": (5.00, 0.50, 6.25, 30.00),
    "gpt-5.6-terra": (2.00, 0.20, 2.50, 12.00),
}

# Past this many input tokens the wide-window models bill a second rate tier for
# the whole request; models absent from LONG_CONTEXT_PRICES bill one flat rate.
LONG_CONTEXT_THRESHOLD = 272_000

# USD per 1M tokens (input, cached input, cache write, output) above
# LONG_CONTEXT_THRESHOLD.
LONG_CONTEXT_PRICES: dict[str, tuple[float, float | None, float | None, float]] = {
    "gpt-5.4": (5.00, 0.50, None, 22.50),
    "gpt-5.4-pro": (60.00, None, None, 270.00),
    "gpt-5.5": (10.00, 1.00, None, 45.00),
    "gpt-5.5-pro": (60.00, None, None, 270.00),
    "gpt-5.6-luna": (0.40, 0.04, 0.50, 1.80),
    "gpt-5.6-sol": (10.00, 1.00, 12.50, 45.00),
    "gpt-5.6-terra": (4.00, 0.40, 5.00, 18.00),
}

# $10.00 per 1k web search tool calls, all models.
WEB_SEARCH_PRICE_PER_CALL = 10.00 / 1000

# Vocabulary values the API accepts only on some model generations. Membership
# alone cannot validate them, so the setter warns instead of failing at send time.
NARROW_VALUES: dict[str, dict[str, str]] = {
    "effort": {
        "minimal": "exists only on the gpt-5 generation",
        "xhigh": "exists only on models after gpt-5.1-codex-max",
        "max": "exists only on the gpt-5.6 family",
    },
    "reasoning_context": {"all_turns": "is rejected by gpt-5.1"},
}


def narrow_value_note(field: str, value: str | None) -> str | None:
    """Warning text for a value whose model support is narrower than the
    vocabulary, or None when the value is universally accepted."""
    reason = NARROW_VALUES.get(field, {}).get(value or "")
    return f"{field}={value} {reason}; the request fails on models without it" if reason else None

# Context windows (total input+output tokens) per model, same ids as PRICES;
# values mirror the model table in docs/docu_openai.md.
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
    "gpt-5.6-luna": 1_050_000,
    "gpt-5.6-sol": 1_050_000,
    "gpt-5.6-terra": 1_050_000,
}

# Tool groups the API refuses to accept in one request
# (mutually_exclusive_parameters); enable_tool keeps them apart.
_TOOL_RIVALS = {"code_interpreter": "shell", "shell": "code_interpreter"}

_SNAPSHOT_SUFFIX = re.compile(r"-\d{4}-\d{2}-\d{2}$")


def price_for(
    model: str, input_tokens: int = 0
) -> tuple[float, float | None, float | None, float] | None:
    """Per-token pricing lookup that tolerates dated snapshot ids, and returns
    the long-context tier once a request crosses LONG_CONTEXT_THRESHOLD."""
    base = model if model in PRICES else _SNAPSHOT_SUFFIX.sub("", model)
    if input_tokens > LONG_CONTEXT_THRESHOLD and base in LONG_CONTEXT_PRICES:
        return LONG_CONTEXT_PRICES[base]
    return PRICES.get(base)


def window_for(model: str) -> int | None:
    """Context-window lookup that tolerates dated snapshot ids."""
    return CONTEXT_WINDOWS.get(model) or CONTEXT_WINDOWS.get(_SNAPSHOT_SUFFIX.sub("", model))


def bounded_float(number: float, low: float, high: float | None, label: str) -> float:
    """Finite and in range, for every numeric field both a CLI flag and /set can
    write. A nan bound is worse than a wrong one: every comparison against it is
    False, so the guards it feeds all fall through instead of disabling anything."""
    if not math.isfinite(number) or number < low or (high is not None and number > high):
        ceiling = f" and {high:g}" if high is not None else ""
        raise ValueError(f"{label} must be a number of at least {low:g}{ceiling}")
    return number


def default_memory_dir() -> Path:
    return Path.home() / ".minx"


def output_root(memory_dir: Path) -> Path:
    """Everything minx writes lives under here, one folder per day."""
    return memory_dir / "output"


def dated_out_dir(memory_dir: Path) -> Path:
    """Today's output folder: images, downloads, job logs, wire logs. The day is
    the local one, the same clock the job logs and wire logs are stamped by."""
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
    effort: str | None = "high"  # None omits reasoning{} (model default)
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
    yes: bool = False  # auto-approve confirmation gates
    auto: bool = False  # answer every gate unasked: background at the shell, yes everywhere else
    stall_notice_seconds: float = 5.0  # 0 disables the notice
    auto_compact_threshold: float = 0.8  # fraction of the context window; 0 disables auto-compaction and overflow recovery
    memory_dir: Path = field(default_factory=default_memory_dir)
    memory_user: str | None = None  # mem0 user_id; defaults to the OS user
    memory_digest: str | None = None  # loaded at startup; kept fresh by the digest listener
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
