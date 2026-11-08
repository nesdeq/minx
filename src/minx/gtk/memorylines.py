"""Memory listing lines split back into their parts for the memory dialog (pure, so it tests without a display)."""

from __future__ import annotations


def parse_entry(line: str) -> tuple[str, str, str] | None:
    """(id, stamp and tier, text) from a memory listing line; None for any other line."""
    head, sep, rest = line.partition("  ")
    if not sep or not head.startswith("id:"):
        return None
    meta, text = split_meta(rest)
    return head.removeprefix("id:"), meta, text


def split_meta(line: str) -> tuple[str, str]:
    """(stamp and tier, text) from a formatted memory entry."""
    meta, closed, text = line.partition("] ")
    if line.startswith("[") and closed:
        return meta.removeprefix("["), text
    return "", line
