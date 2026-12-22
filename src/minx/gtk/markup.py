"""Markdown parsing, incremental while a reply grows, to Pango markup, block signatures and language names; pure, so it tests without a display."""

from __future__ import annotations

import html
import re
from typing import NamedTuple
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

# CommonMark's line endings, which the parser numbers its lines by
_LINE_BREAK = re.compile(r"\r\n?|\n")


def parse(text: str) -> list[SyntaxTreeNode]:
    """The top-level blocks of a markdown document."""
    return SyntaxTreeNode(PARSER.parse(text)).children


def _line_start(text: str, line: int) -> int:
    """Where the 0-based line starts in text."""
    offset = 0
    for _, found in zip(range(line), _LINE_BREAK.finditer(text), strict=False):
        offset = found.end()
    return offset


class IncrementalParse:
    """A growing document's blocks, as a full parse gives them, parsed again only from the last point later text cannot reach back past."""

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self._closed = ""  # the text whose blocks no later text can change
        self._blocks: list[tuple[SyntaxTreeNode, Signature]] = []
        self._references: dict = {}  # the link reference definitions in that text

    def blocks(self, text: str) -> list[tuple[SyntaxTreeNode, Signature]]:
        """Every top-level block of text with its signature; a text that does not extend the last one starts over."""
        if not text.startswith(self._closed):
            self._reset()
        tail = text[len(self._closed):]
        env: dict = {"references": dict(self._references)}
        nodes = SyntaxTreeNode(PARSER.parse(tail, env)).children
        new = {label: ref for label, ref in env["references"].items() if label not in self._references}
        if self._blocks and new:
            # a definition after the closed blocks can turn a [label] in one of them into a link
            self._reset()
            return self.blocks(text)
        fresh = [(node, signature(node)) for node in nodes]
        found = self._blocks + fresh
        self._close(tail, nodes, fresh, new)
        return found

    def _close(self, tail: str, nodes: list[SyntaxTreeNode], fresh: list[tuple[SyntaxTreeNode, Signature]], new: dict) -> None:
        """Makes final the blocks before the latest one that starts on a complete line after a blank one, where no later text can reach back."""
        lines = _LINE_BREAK.split(tail)
        for k in range(len(nodes) - 1, 0, -1):
            span = nodes[k].map
            if span is None:
                return
            line = span[0]
            # a definition from here on can still change or vanish, and a block closed with it would keep what it said
            if any(ref["map"][0] >= line for ref in new.values()):
                return
            # a blank line stops every continuation and lookahead, and a complete line can no longer turn into one
            if line + 1 < len(lines) and not lines[line - 1].strip(" \t"):
                self._references.update(new)
                self._closed += tail[: _line_start(tail, line)]
                self._blocks += fresh[:k]
                return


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


class Signature(NamedTuple):
    """Everything about a block that shapes its widget; equal signatures render alike."""

    kind: tuple  # stays the same while a block only grows
    content: str
    children: tuple[Signature, ...]


def signature(node: SyntaxTreeNode) -> Signature:
    attrs = sorted((str(key), str(value)) for key, value in node.attrs.items())
    return Signature(
        (node.type, node.tag, node.info, node.markup, *attrs),
        node.content,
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
