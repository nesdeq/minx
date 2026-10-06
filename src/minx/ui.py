"""Terminal rendering: every write goes through _raw/_line, which track column 0 so a status never tears a streamed line."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import threading
import unicodedata

from minx.settings import WEB_SEARCH_PRICE_PER_CALL, price_for

_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
_line_start = True
_dirty = False  # output printed since the last prompt rule
_prompt: str | None = None  # the input prompt on screen, which a line printed meanwhile must move above and put back
# Background threads print too; the RLock keeps whole lines from tearing.
_write_lock = threading.RLock()

RESET, BOLD, DIM, ITALIC = "\033[0m", "\033[1m", "\033[2m", "\033[3m"
CYAN, YELLOW, RED, GREEN, MAGENTA = "\033[36m", "\033[33m", "\033[31m", "\033[32m", "\033[35m"

# C0 but \t and \n, DEL, C1 (read as CSI from UTF-8), and bidi controls (Trojan Source, CVE-2021-42574), as escapes so this source cannot be reordered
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
    """Drops control characters from untrusted text so it cannot inject escapes or reorder what is read; \\t and \\n pass."""
    return _CONTROL_RE.sub("", text)


def _hidden(ch: str) -> bool:
    """A character that moves or hides text instead of showing: controls but tab and newline, format characters, line and paragraph separators."""
    return ch not in "\t\n" and unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp")


def reveal_controls(text: str) -> str:
    """Untrusted text with every hidden character written as a visible escape, so an approval shows all that will run."""
    return "".join(ch.encode("unicode_escape").decode("ascii") if _hidden(ch) else ch for ch in text)


def set_color(enabled: bool) -> None:
    global _color
    _color = enabled


def color_enabled() -> bool:
    return _color


def wrap_width() -> int | None:
    """Terminal width for hanging-indent wrapping, or None with color off or output that is not an interactive terminal."""
    if not _color or not sys.stdout.isatty():
        return None
    try:
        cols = os.get_terminal_size(sys.stdout.fileno()).columns
    except OSError:
        return None
    return cols if cols > 0 else None


def _char_width(ch: str) -> int:
    """Terminal cells one character takes: East Asian wide and fullwidth two, combining marks and format characters none."""
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def cell_width(text: str) -> int:
    """Terminal cells text takes, which len() overstates for marks and understates for wide characters."""
    return sum(_char_width(ch) for ch in text)


def _wrapped_lines(text: str, width: int | None, initial: str, subsequent: str) -> list[str]:
    """Word-wraps text by terminal cells with a hanging indent, keeping unbreakable tokens (URLs) whole."""
    if width is None or width <= cell_width(subsequent) + 1:
        return [initial + text]
    lines: list[str] = []
    line, used, bare = initial, cell_width(initial), True  # bare: nothing past the indent yet
    for word in text.split():
        size = cell_width(word)
        if not bare and used + 1 + size > width:
            lines.append(line)
            line, used, bare = subsequent, cell_width(subsequent), True
        if not bare:
            line, used = line + " ", used + 1
        line, used, bare = line + word, used + size, False
    lines.append(line)
    return lines


def _hard_wrapped(token: str, width: int | None, indent: str) -> list[str]:
    """Chunks an unbreakable token (a URL) to the cells under the width; the caller re-indents each row so continuations hang."""
    if width is None or width <= cell_width(indent) + 1:
        return [token]
    room = width - cell_width(indent)
    chunks: list[str] = []
    chunk, used = "", 0
    for ch in token:
        size = _char_width(ch)
        if chunk and used + size > room:
            chunks.append(chunk)
            chunk, used = "", 0
        chunk, used = chunk + ch, used + size
    chunks.append(chunk)
    return chunks


def hyperlink(url: str, label: str) -> str:
    """OSC 8 link whose target rides the escape, so every row of a chunked url opens it all; the caller strips the url first."""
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
        prompt = _prompt  # prompt_open on the main thread takes no lock, so it is read once
        if prompt is not None and sys.stdout.isatty():
            # a background line lands while the user types: erase the prompt row, print above it, then redraw prompt and typing
            sys.stdout.write("\r\033[K")
            _raw(text + "\n")
            sys.stdout.write(prompt.replace("\001", "").replace("\002", "") + _typed())
            sys.stdout.flush()
            return
        ensure_line_start()
        _raw(text + "\n")


def _typed() -> str:
    """What the user has typed at the open prompt, as readline holds it; nothing without readline."""
    history = sys.modules.get("readline")
    return history.get_line_buffer() if history is not None else ""


def prompt_open(prompt: str | None) -> None:
    """Marks an input prompt as on screen, or gone with None, so a line printed meanwhile can move above it."""
    global _prompt
    _prompt = prompt


# These relay untrusted text, so they strip; plain() stays raw for the banner.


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
    prompt = strip_controls(prompt)  # it carries model-chosen paths and names
    ensure_line_start()
    if _color:
        # \001/\002 mark zero-width spans so readline keeps the prompt width right
        styled = f"\001{BOLD}{YELLOW}\002{prompt} {suffix} \001{RESET}\002"
    else:
        styled = f"{prompt} {suffix} "
    global _line_start
    _line_start = False  # the prompt leaves the cursor mid-line until Enter
    prompt_open(styled)
    try:
        reply = input(styled)
    except EOFError:
        return None
    finally:
        prompt_open(None)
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
    """Three-way shell gate, "yes", "background", or "no"; a standing "background" outranks "yes" as the narrower answer."""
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
    """Approval-gate display, every hidden character revealed as an escape so the user reviews the real bytes."""
    body, title = reveal_controls(body), reveal_controls(title)
    _line(paint(f"--- {title} ---", DIM))
    _raw(body if body.endswith("\n") else body + "\n")
    _line(paint("---", DIM))


def cited(citations: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
    """A stream's citations deduplicated, as url -> title and file id -> name, stripped of controls."""
    urls: dict[str, str] = {}
    files: dict[str, str] = {}
    for c in citations:
        kind = c.get("type")
        if kind == "url_citation":
            # web-controlled: a url holds no whitespace and would break its link, a title is one line; coerce and strip first
            url = "".join(strip_controls(str(c.get("url") or "")).split())
            if url:
                urls.setdefault(url, " ".join(strip_controls(str(c.get("title") or "")).split()) or url)
        elif kind in ("file_citation", "container_file_citation"):
            fid = strip_controls(str(c.get("file_id") or ""))
            if fid:
                files.setdefault(fid, " ".join(strip_controls(str(c.get("filename") or "")).split()) or fid)
    return urls, files


def print_citations(citations: list[dict]) -> None:
    """Deduplicated url/file citations collected during a stream."""
    urls, cited_files = cited(citations)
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


def print_usage(usage, model: str, web_calls: int, session_cost: float | None, service_tier: str | None = None) -> None:
    """Per-turn token and cost line from a completed Response's usage block."""
    if usage is None:
        return
    cached = getattr(usage.input_tokens_details, "cached_tokens", 0) or 0
    reasoning = getattr(usage.output_tokens_details, "reasoning_tokens", 0) or 0
    parts = [
        f"in {usage.input_tokens:,} ({cached:,} cached)",
        f"out {usage.output_tokens:,}" + (f" ({reasoning:,} reasoning)" if reasoning else ""),
    ]
    cost = turn_cost(usage, model, web_calls, service_tier)
    if cost is not None:
        parts.append(f"${cost:.6f}")
        if session_cost is not None:
            parts.append(f"session ${session_cost:.4f}")
    _line(paint("  ⏺ " + " | ".join(parts), DIM))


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
