"""Streaming event dispatch: renders semantic events live, ignores unknown ones, and returns the final Response."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field

from minx import ui
from minx.core import content, markdown
from minx.core.conversation import dump_item
from minx.settings import Settings


@dataclass
class StreamContext:
    settings: Settings
    citations: list[dict] = field(default_factory=list)
    container_files: list[tuple[str, str, str]] = field(default_factory=list)
    saved_images: list[str] = field(default_factory=list)
    text_open: bool = False
    dim_open: bool = False
    prefix_printed: bool = False
    began: bool = False  # an output item arrived: the API took the input, and hosted calls may have run
    error: object = None  # what came in place of a completed response: an exception, an error event, a failed response's error
    # held while an event renders and while the watchdog checks and prints, so a notice never lands inside a line
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)
    watchdog: _StallWatchdog | None = field(default=None, repr=False, compare=False)


def _break_text(ctx: StreamContext) -> None:
    """Ends a streaming text/reasoning line before printing a status line."""
    if ctx.text_open or ctx.dim_open:
        ui.newline()
        ctx.text_open = False
        ctx.dim_open = False


def _end_text(ctx: StreamContext, md) -> None:
    """Ends the reply's line for the notice that ends its response, the renderer's held tail printed on that line first."""
    ui.write_delta(md.flush())
    _break_text(ctx)


def _annotation_dict(annotation) -> dict:
    if isinstance(annotation, dict):
        return annotation
    if hasattr(annotation, "model_dump"):
        return dump_item(annotation)
    return {}


_ITEM_ADDED_LABELS = {
    "web_search_call": "web search",
    "file_search_call": "file search",
    "image_generation_call": "image generation",
    "code_interpreter_call": "code interpreter",
    "shell_call": "shell call requested",
    "apply_patch_call": "patch requested",
    "mcp_list_tools": "listing MCP tools",
    "program": "writing a program to drive the tools",
}


# the two dim streams the bridge tells apart for the windows
REASONING_DELTA = "response.reasoning_summary_text.delta"
CODE_DELTA = "response.code_interpreter_call_code.delta"


# Stall notices, one per silence; a shuffled walk keeps repeats apart.
_STALL_LINES = (
    "the model is thinking. allegedly.",
    "somewhere, a GPU sweats...",
    "tokens en route. on foot, apparently.",
    "still nothing. the silence is load-bearing.",
    "it's not ignoring you. it's 'reasoning'.",
    "any second now. probably.",
    "still chewing. big bite, apparently.",
    "your request is very important to the model.",
    "counting to infinity, back shortly.",
    "the model read your message and went quiet.",
    "rummaging through its weights...",
    "hold on, it's having a moment.",
)

# the walk outlives each call, so a new request does not restart it at a line just shown
_deck: list[str] = []


def _stall_line() -> str:
    """The next notice from the shuffled deck, dealt once each and reshuffled only when spent."""
    if not _deck:
        _deck.extend(random.sample(_STALL_LINES, len(_STALL_LINES)))
    return _deck.pop()


class _StallWatchdog:
    """One dim line per silence past the threshold (0 disables), never inside an open line, where it would tear the paragraph."""

    def __init__(self, threshold: float, ctx: StreamContext) -> None:
        self.threshold = threshold
        self._ctx = ctx
        self._last = time.monotonic()
        self._notified = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> _StallWatchdog:
        if self.threshold > 0:
            self._thread.start()
        return self

    def beat(self) -> None:
        """Marks output; the caller holds ctx.lock, under which the watchdog reads both fields."""
        self._last = time.monotonic()
        self._notified = False

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()

    def _run(self) -> None:
        while True:
            with self._ctx.lock:
                silent = time.monotonic() - self._last
                if silent >= self.threshold and not self._notified:
                    if not (self._ctx.text_open or self._ctx.dim_open):
                        ui.status(_stall_line())
                    self._notified = True  # a mid-line stall is consumed, not deferred
                wait = self.threshold if self._notified else self.threshold - silent
            if self._stop.wait(min(wait, threading.TIMEOUT_MAX)):
                return


def start_watchdog(ctx: StreamContext) -> None:
    """Starts the stall notices for one call from its request on, since the wait for response headers is silence too."""
    ctx.watchdog = _StallWatchdog(ctx.settings.stall_notice_seconds, ctx).start()


def stop_watchdog(ctx: StreamContext) -> None:
    if ctx.watchdog is not None:
        ctx.watchdog.stop()


def render_stream(stream, ctx: StreamContext):
    """Consumes the event iterator; returns the final Response or None on error."""
    if ctx.watchdog is None:
        start_watchdog(ctx)
    md = markdown.MarkdownStream(ui.color_enabled(), width=ui.wrap_width())
    try:
        return _consume(stream, ctx, md)
    finally:
        stop_watchdog(ctx)
        # a stream that dies mid-message still owes its held tail and the reset of any open style
        ui.write_delta(md.flush())


# what _render returns for an in-band error event, which ends the stream with no response
_STREAM_ERROR = object()


def _consume(stream, ctx: StreamContext, md):
    final = None
    for event in stream:
        with ctx.lock:
            if ctx.watchdog is not None:
                ctx.watchdog.beat()
            outcome = _render(event, ctx, md)
        if outcome is _STREAM_ERROR:
            return None
        if outcome is not None:
            final = outcome

    _end_text(ctx, md)
    if final is None:
        ui.warn("the stream ended before the response finished")

    # for post-turn download: they expire with the container, 20 idle minutes; a file cited twice is fetched once
    seen: set[tuple[str, str]] = set()
    for c in ctx.citations:
        if c.get("type") == "container_file_citation":
            ref = (c.get("container_id", ""), c.get("file_id", ""))
            if ref not in seen:
                seen.add(ref)
                ctx.container_files.append((*ref, c.get("filename", "")))
    return final


def _render(event, ctx: StreamContext, md):
    """Renders one event; returns the response a terminal event carries, _STREAM_ERROR for an error event, else None."""
    etype = getattr(event, "type", "")

    if etype == "response.output_text.delta":
        if not ctx.prefix_printed:
            ui.write_reply_prefix()
            md.start_at(ui.cell_width(ui.REPLY_PREFIX))
            ctx.prefix_printed = True
        ctx.text_open = True
        ui.write_delta(md.feed(event.delta))

    elif etype == "response.output_text.done":
        ui.write_delta(md.flush())
        _break_text(ctx)

    elif etype == "response.output_text.annotation.added":
        ctx.citations.append(_annotation_dict(event.annotation))

    elif etype == REASONING_DELTA:
        if ctx.settings.show_reasoning:
            ctx.dim_open = True
            ui.write_dim(ui.strip_controls(event.delta))

    elif etype == "response.reasoning_summary_text.done":
        _break_text(ctx)

    elif etype == "response.output_item.added":
        ctx.began = True
        item = event.item
        label = _ITEM_ADDED_LABELS.get(item.type)
        if item.type == "function_call":
            label = f"function call: {item.name}"
        elif item.type == "custom_tool_call":
            label = f"{item.name} requested"
        elif item.type == "mcp_call":
            label = f"MCP call: {getattr(item, 'name', '?')}"
        if label:
            _break_text(ctx)
            ui.status(label)

    elif etype == "response.output_item.done":
        item = event.item
        if item.type == "image_generation_call" and getattr(item, "result", None):
            _break_text(ctx)
            try:
                path = content.save_image(
                    item.result,
                    ctx.settings.out_dir,
                    item.id,
                    ctx.settings.image.output_format,
                )
                ctx.saved_images.append(str(path))
                ui.status(f"image saved: {path}")
            except (OSError, ValueError) as exc:
                # ValueError is base64 the server garbled; it loses the image, never the turn
                ui.warn(f"could not save image: {exc}")

    elif etype == "response.web_search_call.searching":
        _break_text(ctx)
        ui.status("searching the web...")

    elif etype == "response.file_search_call.searching":
        _break_text(ctx)
        ui.status("searching files...")

    elif etype == CODE_DELTA:
        ctx.dim_open = True
        ui.write_dim(ui.strip_controls(event.delta))

    elif etype == "response.code_interpreter_call_code.done":
        _break_text(ctx)

    elif etype == "response.code_interpreter_call.interpreting":
        _break_text(ctx)
        ui.status("interpreting...")

    elif etype in (
        "response.mcp_call.failed",
        "response.mcp_list_tools.failed",
    ):
        _break_text(ctx)
        ui.warn(etype.rsplit(".", 2)[-2].replace("_", " ") + " failed")

    elif etype == "response.refusal.done":
        _break_text(ctx)
        ui.warn(f"refusal: {event.refusal}")

    elif etype == "response.queued":
        ui.status("queued...")

    elif etype == "response.completed":
        return event.response

    elif etype == "response.incomplete":
        response = event.response
        _end_text(ctx, md)
        details = getattr(response, "incomplete_details", None)
        reason = getattr(details, "reason", None) or "unknown reason"
        ui.warn(f"response incomplete: {reason}")
        return response

    elif etype == "response.failed":
        response = event.response
        _end_text(ctx, md)
        err = ctx.error = getattr(response, "error", None)
        ui.error(
            f"response failed: {getattr(err, 'code', '?')}: "
            f"{getattr(err, 'message', 'no message')}"
        )
        return response

    elif etype == "error":
        _end_text(ctx, md)
        ctx.error = event
        ui.error(f"stream error {getattr(event, 'code', '')}: {event.message}")
        return _STREAM_ERROR

    return None
