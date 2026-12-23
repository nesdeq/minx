"""The turn engine: request assembly and the send, render, execute loop, which commits only completed responses."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import IO, Any

import httpx2
from openai import APIError, APIStatusError

from minx import memory, ui
from minx.core import content, events, stores, toolkit
from minx.core.connection import Connection
from minx.core.conversation import (
    SessionUsage,
    StatelessState,
    dump_item,
    history_items,
)
from minx.saved import Saved
from minx.settings import MAX_OUTPUT_TOKENS, Settings, window_for
from minx.tools import clienttools, executors, usertools

# the tool groups that run in the working directory, user tools beside them, which the instructions then name
_WORKDIR_GROUPS = ("python", "shell", "apply_patch")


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
    # the claimed log, held open: reopened by name, a log removed meanwhile would come back world-readable or follow a link put there
    log_file: IO[str] | None = None
    last_context_tokens: int = 0  # total_tokens of the latest response; arms auto-compaction
    compact_pending: bool = False  # set by a mid-turn overflow; forces compaction between turns
    saved: Saved | None = None  # where slash commands save settings; None keeps them to this session
    ephemeral_ids: set[str] = field(default_factory=set)  # call ids of ephemeral outputs the next clean finish evicts
    connection: Connection | None = None  # carries the turns' requests; None sends each over HTTP


def instructions(settings: Settings) -> str:
    """The system text every call carries, compaction's included: the base, the memory policy, the working directory while a tool runs in it, the digest."""
    policy = memory.INSTRUCTIONS if settings.memory_instructions is None else settings.memory_instructions
    text = settings.instructions + policy
    if settings.usertools:
        text += usertools.INSTRUCTIONS
    if settings.usertools or any(group in settings.enabled_tools for group in _WORKDIR_GROUPS):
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
    return content.encodable(text)


def build_request(settings: Settings, input_items: list[dict], tool_round: bool = False) -> dict:
    """responses.create kwargs in a stable order, durable content byte-identical so the prompt cache hits."""
    req: dict = {
        "model": settings.model,
        "instructions": instructions(settings),
        "input": input_items,
    }
    tools = toolkit.build_tools(settings)
    req["include"] = toolkit.build_include(tools)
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
    if tools:
        req["tools"] = tools
    req["store"] = False  # stateless only: nothing is stored at OpenAI, every request holds the whole history
    req["stream"] = True
    return req


def _log(repl: Repl, kind: str, payload: object) -> None:
    """One record in the session's JSONL wire log when logging is on; a response object is dumped only then."""
    if not repl.settings.log_json:
        return
    if repl.log_file is None:
        repl.settings.out_dir.mkdir(parents=True, exist_ok=True)
        # the log is a full transcript, MCP tokens alone redacted: a new file of this session's own, kept off other accounts
        repl.log_path, fd = content.claim(repl.settings.out_dir / f"minx-{content.stamp()}.jsonl", content.PRIVATE_FILE)
        repl.log_file = os.fdopen(fd, "a", encoding="utf-8")
        ui.status(f"logging JSON to {repl.log_path}")
    if hasattr(payload, "model_dump"):
        payload = dump_item(payload)  # as the wire spelled it, like every other record
    if isinstance(payload, dict) and payload.get("tools"):
        payload = dict(payload)
        payload["tools"] = [
            {**tool, "authorization": "[redacted]"}
            if isinstance(tool, dict) and "authorization" in tool
            else tool
            for tool in payload["tools"]
        ]
    record = {"ts": dt.datetime.now().astimezone().isoformat(), "kind": kind, "payload": payload}
    repl.log_file.write(json.dumps(record, default=str) + "\n")
    repl.log_file.flush()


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


def _is_bad_request(error: object) -> bool:
    """Whether an error puts the request itself at fault: a 400, or one reported inside a stream, which has no status of its own."""
    return getattr(error, "status_code", HTTPStatus.BAD_REQUEST) == HTTPStatus.BAD_REQUEST


def _is_context_overflow(error: object) -> bool:
    """True when an error reports the input exceeding the model's context window."""
    if not _is_bad_request(error):
        return False
    if getattr(error, "code", None) == "context_length_exceeded":
        return True
    message = str(getattr(error, "message", "")).lower()
    if "context window" in message or "context length" in message:
        # matched on non-contractual wording; stay loud so a rewording cannot kill overflow recovery silently
        ui.warn("overflow detected from the error text (no structured error code)")
        return True
    return False


def _compacted(repl: Repl, items: list[dict]):
    """The server's compaction of items, under the instructions and the cache key every call carries."""
    return repl.client.responses.compact(
        model=repl.settings.model,
        input=items,
        instructions=instructions(repl.settings),
        prompt_cache_key=repl.settings.cache_key,
        prompt_cache_retention=repl.settings.cache_retention,
    )


def compact_history(repl: Repl) -> tuple[int, int, int]:
    """Replaces the history with its server-side compaction, counted in the session usage; returns (items before, items after, tokens used)."""
    before = len(repl.state.history)
    try:
        result = _compacted(repl, repl.state.history)
    except APIStatusError as exc:
        # a tool output that overflowed its request overflows the compaction too, and the thread could never shrink
        smaller = executors.without_last_outputs(repl.state.history)
        if smaller == repl.state.history or not _is_context_overflow(exc):
            raise
        ui.warn("the history is too large to compact; compacting it without the last tool outputs...")
        result = _compacted(repl, smaller)
    repl.usage.add(result.usage, repl.settings.model, 0, 0)
    repl.state.history = history_items(result.output)
    repl.last_context_tokens = 0  # unknown until the next response reports usage
    return before, len(repl.state.history), result.usage.total_tokens


def maybe_auto_compact(repl: Repl) -> None:
    """Between-turns compaction, forced by a mid-turn overflow or armed once total_tokens crosses the bound: the token count given, else the threshold fraction of the window, never past the input the model takes."""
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
        bound: float | None = repl.settings.auto_compact_tokens
        if bound is None and window is not None:
            bound = min(threshold * window, window - MAX_OUTPUT_TOKENS)
        if bound is None or not repl.last_context_tokens >= bound:
            return
        of = f" of {window:,} token window" if window is not None else " tokens"
        ui.status(f"auto-compacting history ({repl.last_context_tokens:,}{of})...")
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

# the codes that blame the input where no param does (openai.types.responses.ResponseError.code)
_INPUT_CODES = frozenset({
    "invalid_prompt",
    "invalid_image",
    "invalid_image_format",
    "invalid_base64_image",
    "invalid_image_url",
    "image_too_large",
    "image_too_small",
    "image_parse_error",
    "image_content_policy_violation",
    "invalid_image_mode",
    "image_file_too_large",
    "unsupported_image_media_type",
    "empty_image_file",
    "failed_to_download_image",
    "image_file_not_found",
})


def _blamed(error: object, held: int, new: int) -> set[int]:
    """Which of a request's new items, sent after the held ones, an error blames: the one its param names, or every one for the whole input, as an unreadable attachment is named."""
    if not _is_bad_request(error):
        return set()
    param = getattr(error, "param", None) or ""
    match = _INPUT_PARAM_RE.match(param)
    if match is not None:
        return {int(match.group(1)) - held} & set(range(new))
    if param == "input" or (not param and getattr(error, "code", None) in _INPUT_CODES):
        return set(range(new))
    return set()


def _create(repl: Repl, request: dict, ctx: events.StreamContext):
    """Sends the request under the stall watchdog, which render_stream takes over once a stream exists."""
    events.start_watchdog(ctx)
    try:
        return (repl.connection or repl.client.responses).create(**request)
    except BaseException:
        events.stop_watchdog(ctx)
        raise


def _reply_text(output: list) -> str:
    """The reply in output items as the user read it, messages a blank line apart, where output_text runs them together."""
    texts = []
    for item in output:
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


def _last_words(output: list, settings: Settings) -> str:
    """What a response says after its last hosted call: text before one cannot tell what the call found."""
    kinds = [toolkit.call_kind(item, settings) for item in output]
    hosted = [i for i, kind in enumerate(kinds) if kind is not None and kind[1] == "hosted"]
    return _reply_text(output[hosted[-1] + 1 :] if hosted else output)


def _exchange(repl: Repl, ctx: events.StreamContext, pending: list[dict], tool_round: bool):
    """Sends one request and renders its stream; returns the response it ended with, or None when none came."""
    request = build_request(repl.settings, repl.state.build_input(pending), tool_round)
    _log(repl, "request", request)
    try:
        stream = _create(repl, request, ctx)
    except APIStatusError as exc:
        ctx.error = exc  # shown by _after_refusal, unless a compaction answers it
        return None
    except APIError as exc:
        ui.error(f"API error: {exc}")
        return None
    final = None
    try:
        final = events.render_stream(stream, ctx)
    except (APIError, httpx2.HTTPError) as exc:
        # a transport failure during iteration arrives wrapped (APIConnectionError) or raw (httpx2), by SDK release; either ends the turn here
        ui.ensure_line_start()
        ui.error(f"stream failed: {exc}")
        ctx.error = exc
    finally:
        if final is None:
            # the API took the request and sent no usage, so what the call cost is unknown rather than nothing
            repl.usage.add(None, repl.settings.model, 0, len(ctx.saved_images))
            try:
                stream.close()
            except Exception:
                pass
    if final is not None:
        _log(repl, "response", final)
    return final


def _book(repl: Repl, ctx: events.StreamContext, pending: list[dict], final) -> str:
    """Books a response and commits a completed one before showing what came with it, since a file download is where Ctrl+C lands; returns the reply."""
    settings = repl.settings
    web_calls = sum(1 for i in final.output if i.type == "web_search_call")
    service_tier = getattr(final, "service_tier", None)
    repl.usage.add(final.usage, settings.model, web_calls, len(ctx.saved_images), service_tier)
    if final.usage is not None:
        repl.last_context_tokens = final.usage.total_tokens
    if final.status == "completed":
        repl.state.commit(pending, final)
    reply = _reply_text(final.output)
    if reply:
        repl.transcript.append(("minx", reply))
    ui.print_citations(ctx.citations)
    if ctx.container_files:
        stores.download_container_files(repl.client, settings.out_dir, ctx.container_files)
    if settings.stats:
        session_cost = repl.usage.cost if repl.usage.cost_complete else None
        ui.print_usage(final.usage, settings.model, web_calls, session_cost, service_tier)
    return reply


def _after_refusal(repl: Repl, ctx: events.StreamContext, pending: list[dict], tool_round: bool, retried: bool) -> str:
    """Rules on a request that got no completed response: "retry" it without what the API could not take, "drop" a message it never will, or "keep" the turn."""
    error, history = ctx.error, repl.state.history
    overflow = _is_context_overflow(error)
    compacts = overflow and repl.settings.auto_compact_threshold > 0
    # compaction would erase the call ids held outputs answer, and a retry would repeat the hosted calls of a response that began
    fresh = not (tool_round or ctx.began)
    if compacts and fresh and history and not retried:
        ui.warn("context window exceeded; compacting history and retrying...")
        try:
            before, after, _ = compact_history(repl)
        except APIError as exc:
            ui.error(f"compact failed: {exc}")
            return "keep"
        ui.status(f"history compacted: {before} -> {after} items")
        return "retry"
    if isinstance(error, APIStatusError):
        ui.error(f"API {error.status_code}: {error} (request id {error.request_id})")
    if compacts and not fresh:
        repl.compact_pending = True
        return "keep"
    if overflow and fresh and (retried or not history):
        # kept, the oversized message would overflow every later request
        ui.warn(
            "still over the context window after compaction, so this message is not kept; "
            "send it in smaller parts, or /new starts a fresh thread"
            if retried
            else "this message alone exceeds the context window, so it is not kept; send it in smaller parts"
        )
        return "drop"
    if overflow:
        ui.warn("context window exceeded; /compact or /new can free space")
        return "keep"
    blamed = set() if ctx.began else _blamed(error, len(history), len(pending))
    if blamed and not tool_round:
        # kept, the refused message would ride every later request and fail each one the same way
        ui.warn("the API refused this message, so it is not kept; fix it, re-attach any file, and send again")
        return "drop"
    left = [executors.withheld(item) if i in blamed else item for i, item in enumerate(pending)]
    if left == pending:
        return "keep"
    ui.warn("the API refused a tool's output; the model is told so in its place")
    # evicted, the note would claim an output was dropped to save context
    repl.ephemeral_ids.difference_update(pending[i].get("call_id") for i in blamed)
    pending[:] = left
    return "retry"


def run_turn(repl: Repl, pending: list[dict]) -> bool:
    """Runs one turn and says whether it finished; one that ends early is preserved, its dangling calls stubbed so the thread stays valid, except a message the API cannot take, which is not kept."""
    settings, state = repl.settings, repl.state
    turn_user_text = _user_text(pending)
    clean = False
    tool_round = False
    retried = False
    lasting = 0  # tokens counted before the turn's first ephemeral output, all that its eviction is sure to leave
    try:
        while True:
            ctx = events.StreamContext(settings)
            final = _exchange(repl, ctx, pending, tool_round)
            reply = "" if final is None else _book(repl, ctx, pending, final)
            if final is None or final.status != "completed":
                verdict = _after_refusal(repl, ctx, pending, tool_round, retried)
                if verdict == "retry":
                    retried = True
                    continue
                clean = verdict == "drop"
                return False
            work = executors.collect_work(final)
            if work:
                ephemeral = executors.ephemeral_call_ids(work, settings)
                if ephemeral and not repl.ephemeral_ids:
                    lasting = final.usage.total_tokens if final.usage is not None else 0
                repl.ephemeral_ids |= ephemeral
                # outputs land here one by one, so an interrupt mid-batch keeps every one that finished
                pending = []
                tool_round = True
                executors.execute_all(work, settings, pending)
                # calls alone, or text before a hosted call's result, leave the answer unsaid: the model speaks after them
                if not (_last_words(final.output, settings) and clienttools.ends_turn(work, settings)):
                    continue
                # terminal calls: their outputs close the turn, and no request answers them
                state.history.extend(pending)
            if turn_user_text and reply:
                memory.auto_add(turn_user_text, reply)
            if state.evict_ephemeral(repl.ephemeral_ids):
                repl.last_context_tokens = lasting
            repl.ephemeral_ids.clear()
            clean = True
            return True
    except KeyboardInterrupt:
        ui.ensure_line_start()
        ui.warn("interrupted")
        return False
    finally:
        if not clean:
            _preserve_aborted_turn(repl, pending)


def _preserve_aborted_turn(repl: Repl, pending: list[dict]) -> None:
    """Appends the items of an aborted turn that the history lacks and stubs every unanswered call, which the API rejects on the next request."""
    history = repl.state.history
    kept = {id(item) for item in history}
    history.extend([item for item in pending if id(item) not in kept])
    stubs = executors.interrupted_outputs(history)
    if stubs:
        history.extend(stubs)
        # a stubbed call produced no bulky output, and eviction would swap its interrupt note for a claim that one was dropped
        repl.ephemeral_ids.difference_update(
            stub["call_id"] for stub in stubs if stub.get("type") == "function_call_output"
        )
    ui.status("aborted turn kept in context")
