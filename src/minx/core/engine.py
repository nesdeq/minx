"""The turn engine: request assembly and the send, render, execute loop, which commits only completed responses."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx2
from openai import APIError, APIStatusError

from minx import memory, ui
from minx.core import content, events, stores, toolkit
from minx.core.conversation import SessionUsage, StatelessState, history_items
from minx.saved import Saved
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
    saved: Saved | None = None  # where slash commands save settings; None keeps them to this session
    ephemeral_ids: set[str] = field(default_factory=set)  # call ids of ephemeral outputs the next clean finish evicts


def instructions(settings: Settings) -> str:
    """The system text every call carries, compaction's included: the base, the memory policy, the working directory, the digest."""
    text = settings.instructions + (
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
        text += (
            " When a reusable capability is missing, build it with create_tool."
        )
    text += (
        f" Your working directory is {settings.out_dir}: shell commands, Python, "
        "user tools, and patches run there and relative paths resolve against "
        "it, so everything you create or download lands there. Use an absolute "
        "path only for a file that lives elsewhere."
    )
    if settings.memory_digest:
        text += (
            "\n\n# Memory digest (persistent facts about the user)\n"
            + settings.memory_digest
        )
    return text


def build_request(settings: Settings, state, input_items: list[dict], tool_round: bool = False) -> dict:
    """responses.create kwargs in a stable order, durable content byte-identical so the prompt cache hits."""
    req: dict = {
        "model": settings.model,
        "instructions": instructions(settings),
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
    # required binds the first request only: a tool round answered it, and forcing another would loop (the Agents SDK's reset_tool_choice)
    if settings.tool_choice != "auto" and not (tool_round and settings.tool_choice == "required"):
        req["tool_choice"] = settings.tool_choice
    tools = toolkit.build_tools(settings)
    if tools:
        req["tools"] = tools
    req.update(state.request_extras())
    req["stream"] = True
    return req


def _log(repl: Repl, kind: str, payload: object) -> None:
    """One record in the session's JSONL wire log when logging is on; a response object is dumped only then."""
    if not repl.settings.log_json:
        return
    if repl.log_path is None:
        stamp = dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        repl.settings.out_dir.mkdir(parents=True, exist_ok=True)
        # the log is a full transcript, MCP tokens alone redacted: a new file of this session's own, kept off other accounts
        repl.log_path, fd = content.claim(repl.settings.out_dir / f"minx-{stamp}.jsonl", content.PRIVATE_FILE)
        os.close(fd)
        ui.status(f"logging JSON to {repl.log_path}")
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump(mode="json", exclude_none=True, warnings=False)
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
        # matched on non-contractual wording; stay loud so a rewording cannot kill overflow recovery silently
        ui.warn("overflow detected from the error text (no structured error code)")
        return True
    return False


def compact_history(repl: Repl) -> tuple[int, int, int]:
    """Replaces the history with its server-side compaction, counted in the session usage; returns (items before, items after, tokens used)."""
    before = len(repl.state.history)
    result = repl.client.responses.compact(
        model=repl.settings.model,
        input=repl.state.history,
        instructions=instructions(repl.settings),
        prompt_cache_key=repl.settings.cache_key,
        prompt_cache_retention=repl.settings.cache_retention,
    )
    repl.usage.add(result.usage, repl.settings.model, 0, 0)
    repl.state.history = history_items(result.output)
    repl.last_context_tokens = 0  # unknown until the next response reports usage
    return before, len(repl.state.history), result.usage.total_tokens


def maybe_auto_compact(repl: Repl) -> None:
    """Between-turns compaction, forced by a mid-turn overflow or armed once total_tokens crosses the threshold fraction of the window."""
    forced = repl.compact_pending
    repl.compact_pending = False
    if not repl.state.history:
        return
    if forced:
        ui.status("compacting history to make room...")
    else:
        threshold = repl.settings.auto_compact_threshold
        # not (x > 0): a nan disarms here, as 0 does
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


_INPUT_PARAM_RE = re.compile(r"input\[(\d+)\]")


def _blames_new_input(exc: APIStatusError, history_len: int) -> bool:
    """True for a 400 that on a turn's first request blames the new message: a param naming an item past the history, or the whole input, as an unreadable attachment is named."""
    if exc.status_code != HTTPStatus.BAD_REQUEST:
        return False
    if exc.param == "input":
        return True
    match = _INPUT_PARAM_RE.match(exc.param or "")
    return match is not None and int(match.group(1)) >= history_len


def _create(client, request: dict, ctx: events.StreamContext):
    """Sends the request under the stall watchdog, which render_stream takes over once a stream exists."""
    events.start_watchdog(ctx)
    try:
        return client.responses.create(**request)
    except BaseException:
        events.stop_watchdog(ctx)
        raise


def _reply_text(final) -> str:
    """The reply as the user read it, messages a blank line apart, where output_text runs them together."""
    texts = []
    for item in final.output:
        if getattr(item, "type", None) != "message":
            continue
        text = "".join(
            part.text
            for part in getattr(item, "content", None) or ()
            if getattr(part, "type", None) == "output_text"
        )
        if text:
            texts.append(text)
    return "\n\n".join(texts)


def run_turn(repl: Repl, pending: list[dict]) -> bool:
    """Runs one turn and says whether it finished; one that ends early is preserved, its dangling calls stubbed so the thread stays valid, except a message the API cannot take, which is not kept."""
    client, settings, state = repl.client, repl.settings, repl.state
    turn_user_text = _user_text(pending)
    committed = False
    clean = False
    pending_committed = False
    tool_round = False
    stream = None
    overflow_retried = False
    try:
        while True:
            request = build_request(settings, state, state.build_input(pending), tool_round)
            _log(repl, "request", request)
            ctx = events.StreamContext(settings)
            try:
                stream = _create(client, request, ctx)
            except APIStatusError as exc:
                overflow = _is_context_overflow(exc)
                reactive = overflow and settings.auto_compact_threshold > 0
                # salvageable only before a commit: mid-turn, compaction would erase the call ids the held outputs answer
                if reactive and not committed and not overflow_retried and state.history:
                    overflow_retried = True
                    ui.warn("context window exceeded; compacting history and retrying...")
                    try:
                        before, after, _ = compact_history(repl)
                    except APIError as compact_exc:
                        ui.error(f"compact failed: {compact_exc}")
                        return False
                    ui.status(f"history compacted: {before} -> {after} items")
                    continue
                ui.error(f"API {exc.status_code}: {exc} (request id {exc.request_id})")
                if reactive and committed:
                    repl.compact_pending = True  # the finally preserves the turn first
                elif overflow and overflow_retried:
                    # both this branch and the next run before any commit; kept, the oversized message would overflow every later request
                    clean = True
                    ui.warn(
                        "still over the context window after compaction, so this message is not kept; "
                        "send it in smaller parts, or /new starts a fresh thread"
                    )
                elif overflow and not state.history:
                    clean = True
                    ui.warn("this message alone exceeds the context window, so it is not kept; send it in smaller parts")
                elif overflow:
                    ui.warn("context window exceeded; /compact or /new can free space")
                elif not committed and _blames_new_input(exc, len(state.history)):
                    # kept, the refused message would ride every later request and fail each one the same way
                    clean = True
                    ui.warn("the API refused this message, so it is not kept; fix it, re-attach any file, and send again")
                return False
            except APIError as exc:
                ui.error(f"API error: {exc}")
                return False

            try:
                final = events.render_stream(stream, ctx)
            except (APIError, httpx2.HTTPError) as exc:
                # a transport failure during iteration arrives wrapped (APIConnectionError) or raw (httpx2), by SDK release; either ends the turn here
                ui.ensure_line_start()
                ui.error(f"stream failed: {exc}")
                return False
            if final is None:
                return False
            _log(repl, "response", final)

            if final.status == "completed":
                state.commit(pending, final)
                committed = True
                pending_committed = True

            ui.print_citations(ctx.citations)
            if ctx.container_files:
                stores.download_container_files(client, settings.out_dir, ctx.container_files)

            web_calls = sum(1 for i in final.output if i.type == "web_search_call")
            service_tier = getattr(final, "service_tier", None)
            repl.usage.add(final.usage, settings.model, web_calls, len(ctx.saved_images), service_tier)
            if final.usage is not None:
                repl.last_context_tokens = final.usage.total_tokens
            if settings.stats:
                session_cost = repl.usage.cost if repl.usage.cost_complete else None
                ui.print_usage(final.usage, settings.model, web_calls, session_cost, service_tier)

            reply = _reply_text(final)
            if reply:
                repl.transcript.append(("minx", reply))

            if final.status != "completed":
                return False
            work = executors.collect_work(final)
            if not work:
                if turn_user_text and reply:
                    memory.auto_add(turn_user_text, reply)
                if state.evict_ephemeral(repl.ephemeral_ids):
                    repl.last_context_tokens = 0
                repl.ephemeral_ids.clear()
                clean = True
                return True
            repl.ephemeral_ids |= executors.ephemeral_call_ids(work)
            # outputs land here one by one, so an interrupt mid-batch keeps every one that finished
            pending = []
            pending_committed = False
            tool_round = True
            executors.execute_all(work, settings, pending)
    except KeyboardInterrupt:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        ui.ensure_line_start()
        ui.warn("interrupted")
        return False
    finally:
        if not clean:
            _preserve_aborted_turn(repl, pending, pending_committed)


def _preserve_aborted_turn(repl: Repl, pending: list[dict], pending_committed: bool) -> None:
    """Appends an aborted turn's uncommitted items and stubs every unanswered call, which the API rejects on the next request."""
    history = repl.state.history
    if not pending_committed and pending:
        history.extend(pending)
    stubs = executors.interrupted_outputs(history)
    if stubs:
        history.extend(stubs)
        # a stubbed call produced no bulky output, and eviction would swap its interrupt note for a claim that one was dropped
        repl.ephemeral_ids.difference_update(
            stub["call_id"] for stub in stubs if stub.get("type") == "function_call_output"
        )
    ui.status("aborted turn kept in context")
