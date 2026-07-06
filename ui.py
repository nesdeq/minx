"""Terminal rendering primitives: colors, status lines, confirmations, usage."""

from __future__ import annotations

import os
import sys

from settings import WEB_SEARCH_PRICE_PER_CALL, price_for

_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")

RESET, BOLD, DIM, ITALIC = "\033[0m", "\033[1m", "\033[2m", "\033[3m"
CYAN, YELLOW, RED, GREEN, MAGENTA = "\033[36m", "\033[33m", "\033[31m", "\033[32m", "\033[35m"


def set_color(enabled: bool) -> None:
    global _color
    _color = enabled


def paint(text: str, *codes: str) -> str:
    if not _color or not codes:
        return text
    return "".join(codes) + text + RESET


def status(msg: str) -> None:
    print(paint(f"  · {msg}", DIM, CYAN), flush=True)


def info(msg: str) -> None:
    print(paint(msg, DIM), flush=True)


def warn(msg: str) -> None:
    print(paint(f"! {msg}", YELLOW), flush=True)


def error(msg: str) -> None:
    print(paint(f"✗ {msg}", RED), flush=True)


def write_delta(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def write_dim(text: str) -> None:
    sys.stdout.write(paint(text, DIM, ITALIC))
    sys.stdout.flush()


def newline() -> None:
    sys.stdout.write("\n")
    sys.stdout.flush()


def confirm(prompt: str, auto_yes: bool = False) -> bool:
    """Gate for local side effects; EOF counts as decline."""
    if auto_yes:
        info(f"{prompt} [auto-approved]")
        return True
    try:
        reply = input(paint(f"{prompt} [y/N] ", BOLD, YELLOW))
    except EOFError:
        return False
    return reply.strip().lower() in ("y", "yes")


def show_block(body: str, title: str) -> None:
    print(paint(f"--- {title} ---", DIM))
    print(body if body.endswith("\n") else body + "\n", end="")
    print(paint("---", DIM))


def print_citations(citations: list[dict]) -> None:
    """Deduplicated url/file citations collected during a stream."""
    urls: dict[str, str] = {}
    files: dict[str, str] = {}
    for c in citations:
        kind = c.get("type")
        if kind == "url_citation" and c.get("url"):
            urls.setdefault(c["url"], c.get("title") or c["url"])
        elif kind in ("file_citation", "container_file_citation"):
            fid = c.get("file_id", "")
            files.setdefault(fid, c.get("filename") or fid)
    if urls:
        print(paint("  sources:", DIM))
        for n, (url, title) in enumerate(urls.items(), 1):
            print(paint(f"    [{n}] {title} ", DIM) + paint(url, DIM, CYAN))
    if files:
        print(paint("  files cited: " + ", ".join(files.values()), DIM))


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
    print(paint("  ⏺ " + " | ".join(parts), DIM))


def turn_cost(usage, model: str, web_calls: int = 0) -> float | None:
    """USD estimate for one turn; None when the model has no price entry."""
    prices = price_for(model)
    if prices is None or usage is None:
        return None
    per_in, per_cached, per_out = prices
    cached = getattr(usage.input_tokens_details, "cached_tokens", 0) or 0
    uncached = usage.input_tokens - cached
    cost = uncached / 1e6 * per_in + usage.output_tokens / 1e6 * per_out
    cost += cached / 1e6 * (per_cached if per_cached is not None else per_in)
    return cost + web_calls * WEB_SEARCH_PRICE_PER_CALL
