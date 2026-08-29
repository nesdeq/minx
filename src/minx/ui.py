"""Terminal rendering: colors, line-start tracking, status lines, usage.

All output funnels through _raw/_line so ui always knows whether the cursor
sits at column 0; line-oriented output (statuses, warnings, prompts) then can
never append to a half-finished streamed line.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import textwrap
import threading

from minx.settings import WEB_SEARCH_PRICE_PER_CALL, price_for

_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
_line_start = True
_dirty = False  # output printed since the last prompt rule
# Background threads (auto-memory, stall watchdog) also print; the RLock keeps
# whole lines atomic so concurrent writes cannot tear each other.
_write_lock = threading.RLock()

RESET, BOLD, DIM, ITALIC = "\033[0m", "\033[1m", "\033[2m", "\033[3m"
CYAN, YELLOW, RED, GREEN, MAGENTA = "\033[36m", "\033[33m", "\033[31m", "\033[32m", "\033[35m"

# C0 controls except \t and \n, then DEL and the whole C1 block: a terminal that
# decodes C1 from UTF-8 reads U+009B as CSI and U+009D as OSC, so leaving them in
# lets a command erase the line the user is about to approve, exactly as ESC would.
# Then the Unicode reordering controls: a bidi override makes displayed text
# diverge from the bytes that will actually run, which is exactly what an
# approval block must not allow (the Trojan Source technique, CVE-2021-42574).
# Written as escapes on purpose: the literal characters would reorder this
# source too, for anyone reviewing the guard itself.
_CONTROL_RE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f"
    "\u061c"                    # ARABIC LETTER MARK
    "\u200e\u200f"              # LEFT-TO-RIGHT / RIGHT-TO-LEFT MARK
    "\u202a-\u202e"             # embeddings and overrides
    "\u2066-\u2069"             # isolates
    "\u2028\u2029"              # LINE / PARAGRAPH SEPARATOR
    "]"
)


def strip_controls(text: str) -> str:
    """Drops control characters from untrusted text so relayed content cannot
    inject terminal escapes or reorder what the user reads; \\t and \\n pass through."""
    return _CONTROL_RE.sub("", text)


def set_color(enabled: bool) -> None:
    global _color
    _color = enabled


def color_enabled() -> bool:
    return _color


def wrap_width() -> int | None:
    """Terminal width for hanging-indent wrapping, or None when output is not
    an interactive terminal (piped/redirected output is left for the consumer
    to wrap)."""
    if not _color or not sys.stdout.isatty():
        return None
    try:
        cols = os.get_terminal_size(sys.stdout.fileno()).columns
    except OSError:
        return None
    return cols if cols > 0 else None


def _wrapped_lines(text: str, width: int | None, initial: str, subsequent: str) -> list[str]:
    """Word-wrap text with a hanging indent; long unbreakable tokens (URLs) are
    kept whole and left for the terminal to wrap."""
    if width is None or width <= len(subsequent) + 1:
        return [initial + text]
    return textwrap.wrap(
        text,
        width=width,
        initial_indent=initial,
        subsequent_indent=subsequent,
        break_long_words=False,
        break_on_hyphens=False,
    ) or [initial]


def _hard_wrapped(token: str, width: int | None, indent: str) -> list[str]:
    """Chunk an unbreakable token (a URL) to the width; the caller re-indents
    each row, so continuation lines hang instead of dropping to column 0."""
    if width is None or width <= len(indent) + 1:
        return [token]
    room = width - len(indent)
    return [token[i:i + room] for i in range(0, len(token), room)] or [""]


def hyperlink(url: str, label: str) -> str:
    """OSC 8 link: the target rides the escape, not the visible text, so every
    row of a chunked url opens the whole address and the shared id joins those
    rows into one link. The url is control-stripped before it gets here."""
    if not _color:
        return label
    link_id = hashlib.blake2s(url.encode("utf-8"), digest_size=8).hexdigest()
    return f"\033]8;id={link_id};{url}\033\\{label}\033]8;;\033\\"


def paint(text: str, *codes: str) -> str:
    if not _color or not codes:
        return text
    return "".join(codes) + text + RESET


def _raw(text: str) -> None:
    global _line_start, _dirty
    if not text:
        return
    with _write_lock:
        sys.stdout.write(text)
        sys.stdout.flush()
        _line_start = text.endswith("\n")
        _dirty = True


def ensure_line_start() -> None:
    with _write_lock:
        if not _line_start:
            _raw("\n")


def _line(text: str) -> None:
    with _write_lock:
        ensure_line_start()
        _raw(text + "\n")


# line helpers strip control bytes (they relay model/tool/network text);
# plain() stays raw for the banner's own styling


def status(msg: str) -> None:
    _line(paint(f"  · {strip_controls(msg)}", DIM, CYAN))


def info(msg: str) -> None:
    _line(paint(strip_controls(msg), DIM))


def plain(msg: str) -> None:
    _line(msg)


def warn(msg: str) -> None:
    _line(paint(f"! {strip_controls(msg)}", YELLOW))


def error(msg: str) -> None:
    _line(paint(f"✗ {strip_controls(msg)}", RED))


def prompt_string() -> str:
    """REPL prompt; \\001/\\002 mark zero-width spans so readline keeps count."""
    if not _color:
        return "❯ "
    return f"\001{BOLD}{GREEN}\002❯ \001{RESET}\002"


def write_reply_prefix() -> None:
    ensure_line_start()
    _raw(paint("❮ ", DIM, GREEN))


def write_delta(text: str) -> None:
    _raw(text)


def write_dim(text: str) -> None:
    _raw(paint(text, DIM, ITALIC))


def newline() -> None:
    _raw("\n")


def rule() -> None:
    """Purple ___ above the REPL prompt, once per block of output."""
    global _dirty
    with _write_lock:
        if not _dirty:
            return
        _line(paint("___", MAGENTA))
        _dirty = False


def _ask(prompt: str, suffix: str) -> str | None:
    """Styled reply prompt shared by the approval gates; None on EOF."""
    ensure_line_start()
    if _color:
        # \001/\002 mark zero-width spans so readline keeps the prompt width right
        styled = f"\001{BOLD}{YELLOW}\002{prompt} {suffix} \001{RESET}\002"
    else:
        styled = f"{prompt} {suffix} "
    global _line_start
    _line_start = False  # the prompt leaves the cursor mid-line until Enter
    try:
        reply = input(styled)
    except EOFError:
        return None
    _line_start = True
    if not sys.stdin.isatty() and reply:
        info(f"[stdin] {reply}")  # piped input is invisible; echo what was consumed
    return reply


def confirm(prompt: str, auto_yes: bool = False) -> bool:
    """Gate for local side effects; EOF counts as decline."""
    if auto_yes:
        info(f"{prompt} [auto-approved]")
        return True
    reply = _ask(prompt, "[y/N]")
    return reply is not None and reply.strip().lower() in ("y", "yes")


def confirm_shell(prompt: str, auto_yes: bool = False, auto_background: bool = False) -> str:
    """Three-way gate for shell calls: "yes", "background", or "no". A standing
    "background" answer wins over a standing "yes": it is the narrower choice."""
    if auto_background:
        info(f"{prompt} [auto-backgrounded]")
        return "background"
    if auto_yes:
        info(f"{prompt} [auto-approved]")
        return "yes"
    reply = _ask(prompt, "[y/b/N]")
    if reply is None:
        return "no"
    answer = reply.strip().lower()
    if answer in ("y", "yes"):
        return "yes"
    if answer in ("b", "bg", "background"):
        return "background"
    return "no"


def show_block(body: str, title: str) -> None:
    """Approval-gate display; stripped so the user reviews the real bytes."""
    body, title = strip_controls(body), strip_controls(title)
    _line(paint(f"--- {title} ---", DIM))
    _raw(body if body.endswith("\n") else body + "\n")
    _line(paint("---", DIM))


def print_citations(citations: list[dict]) -> None:
    """Deduplicated url/file citations collected during a stream."""
    urls: dict[str, str] = {}
    cited_files: dict[str, str] = {}
    for c in citations:
        kind = c.get("type")
        if kind == "url_citation" and c.get("url"):
            # titles and urls are web-controlled; coerce and strip before the terminal
            url = strip_controls(str(c["url"]))
            urls.setdefault(url, strip_controls(str(c.get("title") or url)))
        elif kind in ("file_citation", "container_file_citation"):
            fid = strip_controls(str(c.get("file_id", "")))
            cited_files.setdefault(fid, strip_controls(str(c.get("filename") or fid)))
    if urls:
        _line(paint("  sources:", DIM))
        width = wrap_width()
        for n, (url, title) in enumerate(urls.items(), 1):
            label = f"    [{n}] "
            indent = " " * len(label)
            for line in _wrapped_lines(title, width, label, indent):
                _line(paint(line, DIM))
            for chunk in _hard_wrapped(url, width, indent):
                _line(indent + hyperlink(url, paint(chunk, DIM, CYAN)))
    if cited_files:
        _line(paint("  files cited: " + ", ".join(cited_files.values()), DIM))


def print_usage(usage, model: str, web_calls: int, session_cost: float | None) -> None:
    """Per-turn token and cost line from a completed Response's usage block."""
    if usage is None:
        return
    cached = getattr(usage.input_tokens_details, "cached_tokens", 0) or 0
    reasoning = getattr(usage.output_tokens_details, "reasoning_tokens", 0) or 0
    parts = [
        f"in {usage.input_tokens:,} ({cached:,} cached)",
        f"out {usage.output_tokens:,}" + (f" ({reasoning:,} reasoning)" if reasoning else ""),
    ]
    cost = turn_cost(usage, model, web_calls)
    if cost is not None:
        parts.append(f"${cost:.6f}")
        if session_cost is not None:
            parts.append(f"session ${session_cost:.4f}")
    _line(paint("  ⏺ " + " | ".join(parts), DIM))


def turn_cost(usage, model: str, web_calls: int = 0) -> float | None:
    """USD estimate for one turn; None when the model has no price entry."""
    if usage is None:
        return None
    prices = price_for(model, usage.input_tokens)  # picks the long-context tier when it applies
    if prices is None:
        return None
    per_in, per_cached, per_write, per_out = prices
    details = usage.input_tokens_details
    cached = getattr(details, "cached_tokens", 0) or 0
    written = getattr(details, "cache_write_tokens", 0) or 0
    # read and written tokens are disjoint subsets of input_tokens; counts above
    # the total would price the turn negative and silently deflate the session
    cached = min(max(cached, 0), usage.input_tokens)
    written = min(max(written, 0), usage.input_tokens - cached)
    uncached = usage.input_tokens - cached - written
    cost = uncached / 1e6 * per_in + usage.output_tokens / 1e6 * per_out
    cost += cached / 1e6 * (per_cached if per_cached is not None else per_in)
    # without a published write rate the write is free and the tokens are
    # ordinary uncached input
    cost += written / 1e6 * (per_write if per_write is not None else per_in)
    return cost + web_calls * WEB_SEARCH_PRICE_PER_CALL
