"""Streaming event consumption: renders semantic events live and returns the
final Response object from response.completed / failed / incomplete.

Event names follow the documented semantic stream event union. Unknown event
types are ignored for forward compatibility.
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field

from minx.core import content
from minx.core import markdown
from minx import ui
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


def _break_text(ctx: StreamContext) -> None:
    """Ends a streaming text/reasoning line before printing a status line."""
    if ctx.text_open or ctx.dim_open:
        ui.newline()
        ctx.text_open = False
        ctx.dim_open = False


def _annotation_dict(annotation) -> dict:
    if isinstance(annotation, dict):
        return annotation
    if hasattr(annotation, "model_dump"):
        return annotation.model_dump(mode="json", exclude_none=True)
    return {}


_ITEM_ADDED_LABELS = {
    "web_search_call": "web search",
    "file_search_call": "file search",
    "image_generation_call": "image generation",
    "code_interpreter_call": "code interpreter",
    "shell_call": "shell call requested",
    "apply_patch_call": "patch requested",
    "custom_tool_call": "python requested",
    "mcp_list_tools": "listing MCP tools",
}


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


class _StallWatchdog:
    """One dim snark line when the stream goes silent past the threshold.

    The threshold lives in Settings (user-approved); 0 disables. Resets on
    every event, so each distinct stall notifies once, walking a shuffled
    pool of lines so consecutive stalls never sound alike. A stall inside an
    open text or reasoning line passes silently: a status line there would
    tear the streamed paragraph and desync the renderer's column tracking.
    """

    def __init__(self, threshold: float, ctx: StreamContext) -> None:
        self.threshold = threshold
        self._ctx = ctx
        self._lines = random.sample(_STALL_LINES, len(_STALL_LINES))
        self._notices = 0
        self._last = time.monotonic()
        self._notified = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "_StallWatchdog":
        if self.threshold > 0:
            self._thread.start()
        return self

    def beat(self) -> None:
        self._last = time.monotonic()
        self._notified = False

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()

    def _run(self) -> None:
        while True:
            silent = time.monotonic() - self._last
            if silent >= self.threshold and not self._notified:
                if not (self._ctx.text_open or self._ctx.dim_open):
                    ui.status(self._lines[self._notices % len(self._lines)])
                    self._notices += 1
                self._notified = True  # a mid-line stall is consumed, not deferred
            wait = self.threshold if self._notified else self.threshold - silent
            if self._stop.wait(wait):
                return


def render_stream(stream, ctx: StreamContext):
    """Consumes the event iterator; returns the final Response or None on error."""
    watchdog = _StallWatchdog(ctx.settings.stall_notice_seconds, ctx).start()
    md = markdown.MarkdownStream(ui.color_enabled(), width=ui.wrap_width())
    try:
        final = _consume(stream, ctx, md, watchdog)
    finally:
        watchdog.stop()
    return final


def _consume(stream, ctx: StreamContext, md, watchdog: _StallWatchdog):
    final = None
    for event in stream:
        watchdog.beat()
        etype = getattr(event, "type", "")

        if etype == "response.output_text.delta":
            if not ctx.prefix_printed:
                ui.write_reply_prefix()
                ctx.prefix_printed = True
            ctx.text_open = True
            ui.write_delta(md.feed(event.delta))

        elif etype == "response.output_text.done":
            ui.write_delta(md.flush())
            _break_text(ctx)

        elif etype == "response.output_text.annotation.added":
            ctx.citations.append(_annotation_dict(event.annotation))

        elif etype == "response.reasoning_summary_text.delta":
            if ctx.settings.show_reasoning:
                ctx.dim_open = True
                ui.write_dim(ui.strip_controls(event.delta))

        elif etype == "response.reasoning_summary_text.done":
            _break_text(ctx)

        elif etype == "response.output_item.added":
            item = event.item
            label = _ITEM_ADDED_LABELS.get(item.type)
            if item.type == "function_call":
                label = f"function call: {item.name}"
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
                except OSError as exc:
                    ui.warn(f"could not save image: {exc}")

        elif etype == "response.image_generation_call.partial_image":
            _break_text(ctx)
            try:
                path = content.save_image(
                    event.partial_image_b64,
                    ctx.settings.out_dir,
                    f"{event.item_id}-partial{event.partial_image_index}",
                    ctx.settings.image.output_format,
                )
                ui.status(f"partial image: {path}")
            except OSError as exc:
                ui.warn(f"could not save partial image: {exc}")

        elif etype == "response.web_search_call.searching":
            _break_text(ctx)
            ui.status("searching the web...")

        elif etype == "response.file_search_call.searching":
            _break_text(ctx)
            ui.status("searching files...")

        elif etype == "response.code_interpreter_call_code.delta":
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
            final = event.response

        elif etype == "response.incomplete":
            final = event.response
            _break_text(ctx)
            details = getattr(final, "incomplete_details", None)
            reason = getattr(details, "reason", None) or "unknown reason"
            ui.warn(f"response incomplete: {reason}")

        elif etype == "response.failed":
            final = event.response
            _break_text(ctx)
            err = getattr(final, "error", None)
            ui.error(
                f"response failed: {getattr(err, 'code', '?')}: "
                f"{getattr(err, 'message', 'no message')}"
            )

        elif etype == "error":
            _break_text(ctx)
            ui.error(f"stream error {getattr(event, 'code', '')}: {event.message}")
            return None

    _break_text(ctx)

    # Collect container file citations for post-turn download (they expire
    # with the container, 20 minutes of inactivity).
    for c in ctx.citations:
        if c.get("type") == "container_file_citation":
            ctx.container_files.append(
                (c.get("container_id", ""), c.get("file_id", ""), c.get("filename", ""))
            )
    return final
