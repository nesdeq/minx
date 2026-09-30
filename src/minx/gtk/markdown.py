"""Markdown as native widgets, re-parsed from the last block and re-rendered block by block while a reply streams."""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Adw, GLib, Gtk
from markdown_it.tree import SyntaxTreeNode

from minx.gtk import markup
from minx.gtk.widgets import CodeView, monospace_family, text_label


class _Block:
    """A rendered block, and how to update it in place from a grown node (None: rebuild)."""

    __slots__ = ("update", "widget")

    def __init__(self, widget: Gtk.Widget, update: Callable[[SyntaxTreeNode], bool] | None = None) -> None:
        self.widget = widget
        self.update = update


def _inline_markup(node: SyntaxTreeNode, monospace: str) -> str:
    return "".join(markup.inline(child, monospace) for child in node.children)


def _text(node: SyntaxTreeNode, css: str | None, monospace: str) -> _Block:
    label = text_label(_inline_markup(node, monospace), *([css] if css else []), markup=True)

    def update(grown: SyntaxTreeNode) -> bool:
        if grown.type != node.type or grown.tag != node.tag:
            return False
        label.set_markup(_inline_markup(grown, monospace))
        return True

    return _Block(label, update)


def _code(node: SyntaxTreeNode) -> _Block:
    language = markup.fence_language(node.info) if node.type == "fence" else ""
    view = CodeView(node.content.removesuffix("\n"), language, language or None)

    def update(grown: SyntaxTreeNode) -> bool:
        if grown.type != node.type or grown.info != node.info:
            return False
        view.set_text(grown.content.removesuffix("\n"))
        return True

    return _Block(view, update)


def _children(node: SyntaxTreeNode, box: Gtk.Box, monospace: str) -> Gtk.Box:
    for child in node.children:
        box.append(build(child, monospace).widget)
    return box


def _list(node: SyntaxTreeNode, monospace: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    markers = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    first = markup.ordered_start(node)
    for index, item in enumerate(node.children):
        marker = "•" if node.type == "bullet_list" else f"{first + index}{item.markup}"
        label = Gtk.Label(label=marker, xalign=1, valign=Gtk.Align.START)
        label.add_css_class("list-marker")
        markers.add_widget(label)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        row = Gtk.Box(spacing=6)
        row.append(label)
        row.append(_children(item, content, monospace))
        box.append(row)
    return box


def _table(node: SyntaxTreeNode, monospace: str) -> Gtk.Grid:
    grid = Gtk.Grid(column_spacing=18, row_spacing=6)
    rows = [(section.type, row) for section in node.children for row in section.children]
    width = max((len(row.children) for _, row in rows), default=1)
    line = 0
    for section, row in rows:
        for column, cell in enumerate(row.children):
            label = text_label(_inline_markup(cell, monospace), markup=True)
            label.set_xalign(markup.cell_xalign(cell))
            if cell.type == "th":
                label.add_css_class("heading")
            grid.attach(label, column, line, 1, 1)
        line += 1
        if section == "thead":
            grid.attach(Gtk.Separator(), 0, line, width, 1)
            line += 1
    return grid


def build(node: SyntaxTreeNode, monospace: str) -> _Block:
    """The widget for one block; inline code in it uses the monospace font family."""
    kind = node.type
    if kind == "paragraph":
        return _text(node, None, monospace)
    if kind == "heading":
        return _text(node, markup.HEADING_CLASSES.get(node.tag, "heading"), monospace)
    if kind in ("fence", "code_block"):
        return _code(node)
    if kind in ("bullet_list", "ordered_list"):
        return _Block(_list(node, monospace))
    if kind == "blockquote":
        quote = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        quote.add_css_class("md-quote")
        return _Block(_children(node, quote, monospace))
    if kind == "table":
        return _Block(_table(node, monospace))
    if kind == "hr":
        return _Block(Gtk.Separator())
    if node.children:
        return _Block(_children(node, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), monospace))
    return _Block(text_label(node.content))


class MarkdownView(Gtk.Box):
    """A markdown document in GNOME's document font; feed() grows it, and only the blocks that changed are rebuilt."""

    def __init__(self, text: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add_css_class("document")
        self._text = text
        self._parse = markup.IncrementalParse()
        self._blocks: list[tuple[tuple, _Block]] = []
        self._scheduled = False
        self._monospace = monospace_family()
        self._watch = 0
        self.connect("map", self._mapped)
        self.connect("unmap", self._unmapped)
        self._render()

    @property
    def text(self) -> str:
        return self._text

    def feed(self, text: str) -> None:
        self._text += text
        if not self._scheduled:
            self._scheduled = True
            GLib.idle_add(self._render_once, priority=GLib.PRIORITY_HIGH_IDLE)

    def finish(self) -> None:
        """A finished reply renders now rather than on the next idle."""
        if self._scheduled:
            self._render()

    def _mapped(self, _view: Gtk.Widget) -> None:
        # the style manager is app-wide, so it is watched only while the view is shown
        self._watch = Adw.StyleManager.get_default().connect("notify::monospace-font-name", self._restyle)
        self._restyle()

    def _unmapped(self, _view: Gtk.Widget) -> None:
        Adw.StyleManager.get_default().disconnect(self._watch)
        self._watch = 0

    def _restyle(self, *_args) -> None:
        """Rebuilds every block once GNOME's monospace font is another family, since inline code names it."""
        family = monospace_family()
        if family == self._monospace:
            return
        self._monospace = family
        for _, block in self._blocks:
            self.remove(block.widget)
        self._blocks.clear()
        self._render()

    def _render_once(self) -> bool:
        self._render()
        return GLib.SOURCE_REMOVE

    def _render(self) -> None:
        self._scheduled = False
        # closed blocks come back with the same signature objects, so comparing them costs next to nothing
        parsed = self._parse.blocks(self._text)
        keep = 0
        shared = min(len(parsed), len(self._blocks))
        while keep < shared and self._blocks[keep][0] == parsed[keep][1]:
            keep += 1
        if keep < shared and keep == len(self._blocks) - 1:
            block = self._blocks[keep][1]
            node, sig = parsed[keep]
            if block.update is not None and block.update(node):
                self._blocks[keep] = (sig, block)
                keep += 1
        for _, block in self._blocks[keep:]:
            self.remove(block.widget)
        del self._blocks[keep:]
        for node, sig in parsed[keep:]:
            block = build(node, self._monospace)
            self.append(block.widget)
            self._blocks.append((sig, block))
