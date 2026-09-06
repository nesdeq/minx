"""The turn engine: request assembly and the send -> render -> execute loop.

A turn is one or more API calls: the first carries the user's message, each
following call returns local tool results, until a response arrives with no
actionable items. State only advances on responses that completed.

Stateless history is kept clear of the context window automatically: the REPL
calls maybe_auto_compact between turns (threshold in Settings), and a
context-overflow 400 compacts and retries in place when the turn can still be
saved, or forces a between-turns compaction after the rollback when it cannot.
"""

from __future__ import annotations

import datetime as dt
import json
import stat
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx2
from openai import APIError, APIStatusError

from minx import memory, ui
from minx.core import events, stores, toolkit
from minx.core.conversation import SessionUsage, StatelessState, dump_item
from minx.settings import Settings, window_for
from minx.tools import executors


@dataclass
class Repl:
    """Everything a session carries between turns."""

    client: Any  # openai.OpenAI; duck-typed so tests can script it
    settings: Settings
    state: StatelessState
    usage: SessionUsage
    attachments: list = field(default_factory=list)
    transcript: list = field(default_factory=list)
    log_path: Path | None = None
    last_context_tokens: int = 0  # total_tokens of the latest response; arms auto-compaction
    compact_pending: bool = False  # set by a mid-turn overflow; forces compaction between turns


def build_request(settings: Settings, state, input_items: list[dict]) -> dict:
    """Assembles responses.create kwargs in a stable order.

    Durable content (instructions, tools) is byte-identical across turns so the
    automatic prompt cache can hit; prompt_cache_key pins routing per session.
    """
    instructions = settings.instructions + (
        " You have persistent memory across sessions: a core digest of "
        "durable facts rides these instructions when present, and a "
        "searchable archive holds everything else. Search it to ground your "
        "reply, not just before asking: call search_memory before asking the "
        "user for a personal fact (location, name, preferences, setup), and "
        "whenever their message references a person, title, work, topic, or "
        "preference you might already have context on, before you answer; ask "
        "the user only when the archive comes up empty. Archive "
        "entries marked auto were machine-extracted and may be wrong; "
        "never present one as confirmed, and never promote one to core "
        "unless the user states it themselves. The turn the user shares a "
        "durable fact or a correction, call save_memory that same turn, "
        "before you finish replying; never defer it. Set core=true for "
        "facts that stay true across sessions and hold whatever machine "
        "or context they run you from: name, age, pronouns, home location "
        "and timezone, languages, profession, hard constraints, and standing "
        "tastes the user states about themselves (the genres, subjects, "
        "people, tools, and styles they love or hate). A plainly stated 'I "
        "love X' or 'I can't stand Y' is a core fact, not chatter. Keep "
        "core=false for volatile, one-off, or host-specific facts. When a "
        "fact changes, set replaces to distinctive text "
        "from the outdated memory so it is deleted, never left to "
        "contradict the new fact. Core saves update the digest immediately."
    )
    if settings.usertools:
        instructions += (
            " When a reusable capability is missing, build it with create_tool."
        )
    instructions += (
        f" Your working directory is {settings.out_dir}: shell commands, Python, "
        "user tools, and patches run there and relative paths resolve against "
        "it, so everything you create or download lands there. Use an absolute "
        "path only for a file that lives elsewhere."
    )
    if settings.memory_digest:
        instructions += (
            "\n\n# Memory digest (persistent facts about the user)\n"
            + settings.memory_digest
        )
    req: dict = {
        "model": settings.model,
        "instructions": instructions,
        "input": input_items,
    }
    include = toolkit.build_include(settings)
    if include:
        req["include"] = include
    if settings.max_output_tokens is not None:
        req["max_output_tokens"] = settings.max_output_tokens
    if settings.parallel_tool_calls is not None:
        req["parallel_tool_calls"] = settings.parallel_tool_calls
    req["prompt_cache_key"] = settings.cache_key
    req["prompt_cache_retention"] = settings.cache_retention
    if settings.effort:
        reasoning: dict = {"effort": settings.effort}
        if settings.effort != "none" and settings.show_reasoning:
            reasoning["summary"] = settings.summary
        if settings.reasoning_context:
            reasoning["context"] = settings.reasoning_context
        req["reasoning"] = reasoning
    if settings.service_tier:
        req["service_tier"] = settings.service_tier
    if settings.temperature is not None and settings.sampling_allowed():
        req["temperature"] = settings.temperature
    if settings.top_p is not None and settings.sampling_allowed():
        req["top_p"] = settings.top_p
    if settings.verbosity:
        req["text"] = {"verbosity": settings.verbosity}
    if settings.tool_choice != "auto":
        req["tool_choice"] = settings.tool_choice
    tools = toolkit.build_tools(settings)
    if tools:
        req["tools"] = tools
    req.update(state.request_extras())
    req["stream"] = True
    return req


def _log(repl: Repl, kind: str, payload: dict) -> None:
    if not repl.settings.log_json:
        return
    if repl.log_path is None:
        stamp = dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        repl.settings.out_dir.mkdir(parents=True, exist_ok=True)
        repl.log_path = repl.settings.out_dir / f"minx-{stamp}.jsonl"
        # the log is a full unredacted transcript; keep it off other accounts
        repl.log_path.touch(mode=stat.S_IRUSR | stat.S_IWUSR, exist_ok=True)
        ui.status(f"logging JSON to {repl.log_path}")
    if isinstance(payload, dict) and payload.get("tools"):
        payload = dict(payload)
        payload["tools"] = [
            {**tool, "authorization": "[redacted]"}
            if isinstance(tool, dict) and "authorization" in tool
            else tool
            for tool in payload["tools"]
        ]
    record = {"ts": dt.datetime.now().astimezone().isoformat(), "kind": kind, "payload": payload}
    with repl.log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, default=str) + "\n")


def _user_text(items: list[dict]) -> str:
    for item in items:
        if isinstance(item, dict) and item.get("role") == "user":
            content = item.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "\n".join(
                    part.get("text", "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "input_text"
                )
    return ""


def _is_context_overflow(exc: APIStatusError) -> bool:
    """True when a 400 reports the input exceeding the model's context window."""
    if exc.status_code != HTTPStatus.BAD_REQUEST:
        return False
    if getattr(exc, "code", None) == "context_length_exceeded":
        return True
    message = str(exc).lower()
    if "context window" in message or "context length" in message:
        # matched on non-contractual wording; stay loud so a rewording cannot
        # kill overflow recovery silently
        ui.warn("overflow detected from the error text (no structured error code)")
        return True
    return False


def compact_history(repl: Repl) -> tuple[int, int, int]:
    """Replaces the history with its server-side compaction; returns
    (items before, items after, tokens the compact call used)."""
    before = len(repl.state.history)
    result = repl.client.responses.compact(
        model=repl.settings.model,
        input=repl.state.history,
        instructions=repl.settings.instructions,
    )
    repl.state.history = [dump_item(item) for item in result.output]
    repl.last_context_tokens = 0  # unknown until the next response reports usage
    return before, len(repl.state.history), result.usage.total_tokens


def maybe_auto_compact(repl: Repl) -> None:
    """Between-turns compaction: forced by a mid-turn overflow, or triggered
    when the last response's total_tokens crossed the threshold fraction of
    the model's context window. /compact stays the manual path."""
    forced = repl.compact_pending
    repl.compact_pending = False
    if not repl.state.history:
        return
    if forced:
        ui.status("compacting history to make room...")
    else:
        threshold = repl.settings.auto_compact_threshold
        # not (x > 0), never x <= 0: nan fails every comparison, so the plain
        # guard would fall through and compact on every turn instead of never
        if not threshold > 0:
            return
        window = window_for(repl.settings.model)
        if window is None or not repl.last_context_tokens >= threshold * window:
            return
        ui.status(
            f"auto-compacting history ({repl.last_context_tokens:,} of "
            f"{window:,} token window)..."
        )
    try:
        before, after, used = compact_history(repl)
    except APIError as exc:
        ui.warn(f"auto-compact failed: {exc}")
        return
    except KeyboardInterrupt:
        ui.ensure_line_start()
        ui.warn("auto-compact interrupted; history unchanged")
        return
    tail = "; send your message again" if forced else "; cache resets next call"
    ui.status(f"history compacted: {before} -> {after} items ({used:,} tokens used{tail})")


def run_turn(repl: Repl, pending: list[dict]) -> None:
    """Runs one turn. A turn that ends early (interrupt, stream failure,
    overflow) is preserved, not erased: its pending items join history and
    every dangling tool call is answered with an interrupt stub, so the
    thread stays valid and the model keeps the context next turn."""
    client, settings, state = repl.client, repl.settings, repl.state
    turn_user_text = _user_text(pending)
    committed = False
    clean = False
    pending_committed = False
    stream = None
    overflow_retried = False
    ephemeral_ids: set[str] = set()
    try:
        while True:
            request = build_request(settings, state, state.build_input(pending))
            _log(repl, "request", request)
            try:
                stream = client.responses.create(**request)
            except APIStatusError as exc:
                overflow = _is_context_overflow(exc)
                reactive = overflow and settings.auto_compact_threshold > 0
                # Salvageable only before a commit: mid-turn, the held outputs
                # pair with call ids compaction would erase, so the turn is
                # preserved and the forced compaction waits until between turns.
                if reactive and not committed and not overflow_retried and state.history:
                    overflow_retried = True
                    ui.warn("context window exceeded; compacting history and retrying...")
                    try:
                        before, after, _ = compact_history(repl)
                    except APIError as compact_exc:
                        ui.error(f"compact failed: {compact_exc}")
                        return
                    ui.status(f"history compacted: {before} -> {after} items")
                    continue
                ui.error(f"API {exc.status_code}: {exc} (request id {exc.request_id})")
                if reactive and committed:
                    repl.compact_pending = True  # the finally preserves the turn first
                elif overflow and overflow_retried:
                    ui.warn("still over the context window after compaction; the message itself may be too large")
                elif overflow:
                    ui.warn("context window exceeded; /compact or /new can free space")
                return
            except APIError as exc:
                ui.error(f"API error: {exc}")
                return

            ctx = events.StreamContext(settings)
            try:
                final = events.render_stream(stream, ctx)
            except (APIError, httpx2.HTTPError) as exc:
                # the SDK wraps in-band SSE errors only; transport failures
                # during iteration arrive as httpx2 errors
                ui.ensure_line_start()
                ui.error(f"stream failed: {exc}")
                return
            if final is None:
                return
            _log(repl, "response", final.model_dump(mode="json", exclude_none=True, warnings=False))

            if final.status == "completed":
                state.commit(pending, final)
                committed = True
                pending_committed = True

            ui.print_citations(ctx.citations)
            if ctx.container_files:
                stores.download_container_files(client, settings.out_dir, ctx.container_files)

            web_calls = sum(1 for i in final.output if i.type == "web_search_call")
            repl.usage.add(final.usage, settings.model, web_calls, len(ctx.saved_images))
            if final.usage is not None:
                repl.last_context_tokens = final.usage.total_tokens
            if settings.stats:
                session_cost = repl.usage.cost if repl.usage.cost_complete else None
                ui.print_usage(final.usage, settings.model, web_calls, session_cost)

            if final.output_text:
                repl.transcript.append(("minx", final.output_text))

            if final.status != "completed":
                return
            work = executors.collect_work(final)
            if not work:
                if turn_user_text and final.output_text:
                    memory.auto_add(turn_user_text, final.output_text)
                if state.evict_ephemeral(ephemeral_ids):
                    repl.last_context_tokens = 0
                clean = True
                return
            ephemeral_ids |= executors.ephemeral_call_ids(work)
            pending = executors.execute_all(work, settings)
            pending_committed = False
    except KeyboardInterrupt:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        ui.ensure_line_start()
        ui.warn("interrupted")
        return
    finally:
        if not clean:
            _preserve_aborted_turn(state, pending, pending_committed)


def _preserve_aborted_turn(state, pending: list[dict], pending_committed: bool) -> None:
    """Keeps an aborted turn in history: uncommitted pending items (the user
    message or executed tool outputs) are appended, and every tool call still
    unanswered gets an interrupt stub, because a thread carrying an
    unanswered call is rejected by the API on the next request."""
    if not pending_committed and pending:
        state.history.extend(pending)
    stubs = executors.interrupted_outputs(state.history)
    if stubs:
        state.history.extend(stubs)
    ui.status("aborted turn kept in context")
