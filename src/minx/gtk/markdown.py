"""Markdown as native widgets, re-parsed from the last block and re-rendered block by block while a reply streams."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from gi.repository import Adw, GLib, Gtk
from markdown_it.tree import SyntaxTreeNode

from minx.gtk import markup
from minx.gtk.widgets import CodeView, monospace_family, text_label


class _Block:
    """A rendered block, and how to show a grown node of its kind in place (None: rebuild)."""

    __slots__ = ("update", "widget")

    def __init__(self, widget: Gtk.Widget, update: Callable[[SyntaxTreeNode, markup.Signature], None] | None = None) -> None:
        self.widget = widget
        self.update = update


class _Blocks:
    """The blocks in a box: show() keeps the unchanged ones, grows the last one there in place and builds the rest."""

    def __init__(self, box: Gtk.Box, build_block: Callable[[SyntaxTreeNode, markup.Signature], _Block]) -> None:
        self._box = box
        self._build = build_block
        self._shown: list[tuple[markup.Signature, _Block]] = []

    def show(self, parsed: list[tuple[SyntaxTreeNode, markup.Signature]]) -> None:
        keep = 0
        shared = min(len(parsed), len(self._shown))
        while keep < shared and self._shown[keep][0] == parsed[keep][1]:
            keep += 1
        if keep < shared and keep == len(self._shown) - 1:
            shown, block = self._shown[keep]
            node, sig = parsed[keep]
            if block.update is not None and shown.kind == sig.kind:
                block.update(node, sig)
                self._shown[keep] = (sig, block)
                keep += 1
        for _, block in self._shown[keep:]:
            self._box.remove(block.widget)
        del self._shown[keep:]
        for node, sig in parsed[keep:]:
            block = self._build(node, sig)
            self._box.append(block.widget)
            self._shown.append((sig, block))


def _inline_markup(node: SyntaxTreeNode, monospace: str) -> str:
    return "".join(markup.inline(child, monospace) for child in node.children)


def _text(node: SyntaxTreeNode, css: str | None, monospace: str) -> _Block:
    label = text_label(_inline_markup(node, monospace), *([css] if css else []), markup=True)
    return _Block(label, lambda grown, _sig: label.set_markup(_inline_markup(grown, monospace)))


def _code(node: SyntaxTreeNode) -> _Block:
    language = markup.fence_language(node.info) if node.type == "fence" else ""
    view = CodeView(node.content.removesuffix("\n"), language, language or None)
    return _Block(view, lambda grown, _sig: view.set_text(grown.content.removesuffix("\n")))


def _children(node: SyntaxTreeNode, sig: markup.Signature, box: Gtk.Box,
              build_child: Callable[[SyntaxTreeNode, markup.Signature], _Block]) -> _Block:
    blocks = _Blocks(box, build_child)

    def update(grown: SyntaxTreeNode, grown_sig: markup.Signature) -> None:
        blocks.show(list(zip(grown.children, grown_sig.children, strict=True)))

    update(node, sig)
    return _Block(box, update)


def _list(node: SyntaxTreeNode, sig: markup.Signature, monospace: str) -> _Block:
    markers = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
    first = markup.ordered_start(node)

    def row(item: SyntaxTreeNode, item_sig: markup.Signature) -> _Block:
        marker = "•" if node.type == "bullet_list" else f"{first + item.siblings.index(item)}{item.markup}"
        label = Gtk.Label(label=marker, xalign=1, valign=Gtk.Align.START)
        label.add_css_class("list-marker")
        markers.add_widget(label)
        content = _children(item, item_sig, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True),
                            partial(build, monospace=monospace))
        line = Gtk.Box(spacing=6)
        line.append(label)
        line.append(content.widget)
        return _Block(line, content.update)

    return _children(node, sig, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), row)


def _table(node: SyntaxTreeNode, sig: markup.Signature, monospace: str) -> _Block:
    grid = Gtk.Grid(column_spacing=18, row_spacing=6)
    labels: dict[tuple[int, int], Gtk.Label] = {}

    def update(grown: SyntaxTreeNode, _sig: markup.Signature) -> None:
        rows = [row for section in grown.children for row in section.children]
        cells = {(column, line): cell for line, row in enumerate(rows) for column, cell in enumerate(row.children)}
        for place in labels.keys() - cells.keys():
            grid.remove(labels.pop(place))
        for (column, line), cell in cells.items():
            label = labels.get((column, line))
            if label is None:
                heading = cell.type == "th"
                label = labels[column, line] = text_label("", *(["heading"] if heading else []), markup=True)
                grid.attach(label, column, line if heading else line + 1, 1, 1)  # the rule under the header takes a line
            label.set_markup(_inline_markup(cell, monospace))
            label.set_xalign(markup.cell_xalign(cell))

    update(node, sig)
    [header] = node.children[0].children
    grid.attach(Gtk.Separator(), 0, 1, len(header.children), 1)
    return _Block(grid, update)


def build(node: SyntaxTreeNode, sig: markup.Signature, monospace: str) -> _Block:
    """The widget for one block; inline code in it uses the monospace font family."""
    kind = node.type
    if kind == "paragraph":
        return _text(node, None, monospace)
    if kind == "heading":
        return _text(node, markup.HEADING_CLASSES.get(node.tag, "heading"), monospace)
    if kind in ("fence", "code_block"):
        return _code(node)
    if kind in ("bullet_list", "ordered_list"):
        return _list(node, sig, monospace)
    if kind == "blockquote":
        quote = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        quote.add_css_class("md-quote")
        return _children(node, sig, quote, partial(build, monospace=monospace))
    if kind == "table":
        return _table(node, sig, monospace)
    if kind == "hr":
        return _Block(Gtk.Separator())
    if node.children:
        return _children(node, sig, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), partial(build, monospace=monospace))
    return _Block(text_label(node.content))


class MarkdownView(Gtk.Box):
    """A markdown document in GNOME's document font; feed() grows it, and only what changed is built anew."""

    def __init__(self, text: str = "") -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add_css_class("document")
        self._text = text
        self._parse = markup.IncrementalParse()
        self._blocks = _Blocks(self, lambda node, sig: build(node, sig, self._monospace))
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
        self._blocks.show([])
        self._render()

    def _render_once(self) -> bool:
        self._render()
        return GLib.SOURCE_REMOVE

    def _render(self) -> None:
        self._scheduled = False
        # closed blocks come back with the same signature objects, so comparing them costs next to nothing
        self._blocks.show(self._parse.blocks(self._text))
