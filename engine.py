"""The turn engine: request assembly and the send -> render -> execute loop.

A turn is one or more API calls: the first carries the user's message, each
following call returns local tool results, until a response arrives with no
actionable items. State only advances on responses that completed.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path

from openai import APIError, APIStatusError

import events
import executors
import stores
import toolkit
import ui
from conversation import SessionUsage
from settings import Settings


@dataclass
class Repl:
    """Everything a session carries between turns."""

    client: object
    settings: Settings
    state: object
    usage: SessionUsage
    attachments: list = field(default_factory=list)
    transcript: list = field(default_factory=list)
    log_path: Path | None = None


def build_request(settings: Settings, state, input_items: list[dict]) -> dict:
    """Assembles responses.create kwargs in a stable order.

    Durable content (instructions, tools) is byte-identical across turns so the
    automatic prompt cache can hit; prompt_cache_key pins routing per session.
    """
    req: dict = {
        "model": settings.model,
        "instructions": settings.instructions,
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
        if settings.effort != "none":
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
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        repl.settings.out_dir.mkdir(parents=True, exist_ok=True)
        repl.log_path = repl.settings.out_dir / f"minx-{stamp}.jsonl"
        ui.status(f"logging JSON to {repl.log_path}")
    record = {"ts": dt.datetime.now().isoformat(), "kind": kind, "payload": payload}
    with repl.log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, default=str) + "\n")


def run_turn(repl: Repl, pending: list[dict]) -> None:
    client, settings, state = repl.client, repl.settings, repl.state

    while True:
        request = build_request(settings, state, state.build_input(pending))
        _log(repl, "request", request)
        try:
            stream = client.responses.create(**request)
        except APIStatusError as exc:
            ui.error(f"API {exc.status_code}: {exc} (request id {exc.request_id})")
            return
        except APIError as exc:
            ui.error(f"API error: {exc}")
            return

        ctx = events.StreamContext(settings)
        try:
            final = events.render_stream(stream, ctx)
        except KeyboardInterrupt:
            stream.close()
            ui.newline()
            ui.warn("interrupted; partial response discarded")
            return
        if final is None:
            return
        _log(repl, "response", final.model_dump(mode="json", exclude_none=True, warnings=False))

        if final.status == "completed":
            state.commit(pending, final)

        ui.print_citations(ctx.citations)
        if ctx.container_files:
            stores.download_container_files(client, settings.out_dir, ctx.container_files)

        web_calls = sum(1 for i in final.output if i.type == "web_search_call")
        repl.usage.add(final.usage, settings.model, web_calls, len(ctx.saved_images))
        session_cost = repl.usage.cost if repl.usage.cost_complete else None
        ui.print_usage(final.usage, settings.model, web_calls, session_cost)

        if final.output_text:
            repl.transcript.append(("minx", final.output_text))

        if final.status != "completed":
            return
        work = executors.collect_work(final)
        if not work:
            return
        try:
            pending = executors.execute_all(work, settings)
        except KeyboardInterrupt:
            ui.newline()
            ui.warn("tool execution interrupted; turn abandoned")
            return
