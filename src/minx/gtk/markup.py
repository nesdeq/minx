"""Markdown to Pango markup, block signatures, and language names; pure, so it tests without a display."""

from __future__ import annotations

import html
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

# CommonMark plus the tables and strikethrough minx's own renderer draws; raw HTML stays text
PARSER = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])

LINK_SCHEMES = ("http", "https", "mailto")

HEADING_CLASSES = {"h1": "title-2", "h2": "title-3", "h3": "title-4"}

_WRAPPERS = {"strong": "b", "em": "i", "s": "s"}

_LANGUAGE_ALIASES = {
    "py": "python3",
    "python": "python3",
    "bash": "sh",
    "zsh": "sh",
    "shell": "sh",
    "console": "sh",
    "shellsession": "sh",
}

_ALIGNMENTS = {"left": 0.0, "center": 0.5, "right": 1.0}


def parse(text: str) -> list[SyntaxTreeNode]:
    """The top-level blocks of a markdown document."""
    return SyntaxTreeNode(PARSER.parse(text)).children


def escape(text: str) -> str:
    return html.escape(text, quote=True)


def safe_href(href: object) -> str | None:
    """The link target when its scheme is one a click may open, else None."""
    if not isinstance(href, str):
        return None
    try:
        scheme = urlsplit(href).scheme.lower()
    except ValueError:
        return None
    return href if scheme in LINK_SCHEMES else None


def inline(node: SyntaxTreeNode, monospace: str) -> str:
    """Pango markup for the inline content under a node; code spans use the monospace font family."""
    return "".join(_inline(child, monospace) for child in node.children)


def _inline(node: SyntaxTreeNode, monospace: str) -> str:
    kind = node.type
    if kind in ("softbreak", "hardbreak"):
        return "\n"  # minx keeps a model's single newlines as line breaks
    if kind == "code_inline":
        return f'<span font_family="{escape(monospace)}" background="#8080802e">{escape(node.content)}</span>'
    if kind in _WRAPPERS:
        tag = _WRAPPERS[kind]
        return f"<{tag}>{inline(node, monospace)}</{tag}>"
    if kind in ("link", "image"):
        href = safe_href(node.attrs.get("href" if kind == "link" else "src"))
        label = inline(node, monospace)
        if href is None:
            return label
        return f'<a href="{escape(href)}">{label or escape(href)}</a>'
    if node.children:
        return inline(node, monospace)
    return escape(node.content)


def signature(node: SyntaxTreeNode) -> tuple:
    """Everything about a block that shapes its widget; equal signatures render alike."""
    return (
        node.type,
        node.tag,
        node.info,
        node.markup,
        node.content,
        node.hidden,
        tuple(sorted((str(key), str(value)) for key, value in node.attrs.items())),
        tuple(signature(child) for child in node.children),
    )


def ordered_start(node: SyntaxTreeNode) -> int:
    try:
        return int(node.attrs.get("start", 1))
    except (TypeError, ValueError):
        return 1


def cell_xalign(node: SyntaxTreeNode) -> float:
    style = str(node.attrs.get("style", ""))
    return _ALIGNMENTS.get(style.removeprefix("text-align:"), 0.0)


def fence_language(info: str) -> str:
    """The language a fence's info string names, as a GtkSourceView id or extension."""
    words = info.split()
    name = words[0].lower() if words else ""
    return _LANGUAGE_ALIASES.get(name, name)


def block_language(title: str) -> str | None:
    """The language of a block minx shows for review, read off its title."""
    if title == "python" or title.startswith("create_tool"):
        return "python3"
    if title == "shell":
        return "sh"
    if title.startswith("apply_patch"):
        return "diff"
    if title.startswith("MCP "):
        return "json"
    return None
