# OpenAI API analysis (verified 2026-07-06)

**Status:** superseded by [openai.md](openai.md), the maintained full
reference; kept as the condensed research pass.

Research basis: official docs at developers.openai.com (platform.openai.com
301s there now), the openai-python 2.44.0 wheel source (OpenAPI-generated
types), the openai-agents-python repo @ HEAD, and live probing with minx
against the production API. Every claim below was verified against at least
one primary source; live findings are marked (live).

## The lay of the land

- **Responses API** (`POST /v1/responses`) is the primary API. Chat
  Completions remains for legacy; Assistants lives under `client.beta`.
  OpenAI's own guidance: use the Responses API directly when one model call
  plus tools and app-owned logic suffices; use the **Agents SDK**
  (`openai-agents`, v0.17.7) when the SDK should own orchestration, handoffs,
  sessions, guardrails, tracing. The Agents SDK drives the Responses API
  underneath and auto-injects a `prompt_cache_key`.
- **Python SDK**: `openai` 2.44.0. Client reads `OPENAI_API_KEY`; retries
  default 2 (408/409/429/5xx + connection errors, exponential 0.5s..8s);
  timeout 600s. Notable resources: `responses` (create/retrieve/delete/
  cancel/parse/stream/compact/input_tokens.count/input_items.list, plus a
  WebSocket `connect`), `conversations`, `vector_stores`, `containers`,
  `images`, `videos` (Sora), `realtime`, `webhooks`, `evals`, `skills`,
  `admin`, `uploads`, `batches`, `fine_tuning`.

## Models (July 2026)

| Model | Ctx | Max out | $/1M in / cached / out | Notes |
|---|---|---|---|---|
| gpt-5.5 | 1,050k | 128k | 5.00 / 0.50 / 30.00 | flagship, effort default medium, +xhigh |
| gpt-5.4 | 1,050k | 128k | 2.50 / 0.25 / 15.00 | effort default none, tool_search |
| gpt-5.2 | 400k | 128k | 1.75 / 0.175 / 14.00 | previous frontier |
| **gpt-5.1** (minx default) | 400k | 128k | 1.25 / 0.125 / 10.00 | effort **default none**; none/low/medium/high; no minimal/xhigh |
| gpt-5.1-codex-mini | 400k | 128k | 0.25 / 0.025 / 2.00 | cheap codex |
| gpt-5.4-mini / -nano | 400k | 128k | 0.75/0.075/4.50 / 0.20/0.02/1.25 | Agents SDK default is gpt-5.4-mini |

`temperature`/`top_p` on gpt-5.1+ are honored only at effort `none`.
Knowledge cutoff gpt-5.1: 2024-09-30.

## Request essentials (responses.create)

- `instructions` are NOT carried across `previous_response_id`; resend each call.
- `conversation` and `previous_response_id` are mutually exclusive.
- `store` defaults true (30-day retention); stateless flows use
  `store: false` + `include: ["reasoning.encrypted_content"]` and must echo
  ALL output items (reasoning included) back as input.
- `reasoning: {effort, summary: auto|concise|detailed, context: auto|current_turn|all_turns}`.
- `text: {verbosity: low|medium|high, format: json_schema for structured output}`.
- Newer params: `context_management` (server-side compaction),
  `moderation`, `stream_options.include_obfuscation`, `background`,
  `service_tier: auto|default|flex|scale|priority`, `safety_identifier`
  (replaces deprecated `user` together with `prompt_cache_key`).
  `truncation` is deprecated.
- Pre-flight token counting: `client.responses.input_tokens.count(...)`.
- Manual compaction: `client.responses.compact(model, input, instructions)`
  returns user messages + one compaction item (live: 4 items -> 3, context
  survives).

## Prompt caching

- Automatic prefix caching, no fee: prompts >= 1024 tokens, 128-token
  increments, routing by hash of roughly the first 256 tokens.
- Cache identity is the byte-exact prefix (instructions, tool definitions,
  history order); `prompt_cache_key` only steers routing. (live) Two
  processes with different keys but identical prefixes still hit each
  other's cache.
- `prompt_cache_retention`: `in_memory` (5-10 min, up to 1h) or `24h`
  (free; default for non-ZDR orgs since 2026-05-29).
- 90% discount on cached input (gpt-5.1: $0.125 vs $1.25). Reported in
  `usage.input_tokens_details.cached_tokens`, present on the streaming
  `response.completed` event. Caching applies to server-expanded history in
  chain/conversation modes. Keep one prefix+key combo under ~15 RPM.
- (live) Typical minx turn: ~6k input tokens, ~5.9k cached from the second
  call on; observed cost drop $0.0078 -> $0.0010 per call.

## Tools

Declared in `tools[]`; the model decides usage, `tool_choice` overrides
(`auto|none|required`, forced `{type:function, name}`, or
`{type:"allowed_tools", mode, tools}`).

- **function**: flattened `{type, name, description, parameters, strict}`;
  strict needs `additionalProperties:false` + all keys required (nullable
  types for optionals). Emits `function_call` (call_id, arguments JSON
  string); answer with `function_call_output`.
- **custom**: freeform text input, optional lark/regex grammar; emits
  `custom_tool_call` (input is raw text); answer `custom_tool_call_output`.
  No parallel tool calling with custom tools.
- **web_search**: `search_context_size`, `user_location`,
  `filters.allowed_domains/blocked_domains` (<=100, schemeless),
  `external_web_access`; citations arrive as `url_citation` annotations;
  `include: ["web_search_call.action.sources"]` returns every URL consulted.
  $10/1k calls. `web_search_preview` is legacy. (live) Works on gpt-5.1 at
  effort none despite the docs' supported-model list omitting it; produces
  hidden reasoning tokens.
- **image_generation**: models gpt-image-1 (tool default) / 1-mini / 1.5 /
  gpt-image-2 (arbitrary WxH, no transparent background, rejects
  input_fidelity); `partial_images 0-3` streams frames via
  `response.image_generation_call.partial_image`; result is base64 in the
  `image_generation_call` item; multi-turn edits reference the prior call
  through chained state. (live) Works on gpt-5.1 despite docs list omission;
  red square -> "make it blue" -> blue square through previous_response_id.
- **shell** (local env): emits `shell_call` with `action.commands[]`,
  optional `timeout_ms`, `max_output_length` (characters, combined
  stdout+stderr); answer `shell_call_output` with
  `[{stdout, stderr, outcome: {type: exit, exit_code} | {type: timeout}}]`,
  echoing `max_output_length`. No dedicated stream events. `local_shell` is
  the outdated codex-mini variant.
- **apply_patch**: emits `apply_patch_call` with
  `operation: create_file|update_file|delete_file (path, diff)`; V4A diffs
  (+/-/space prefixes, `@@ anchor` scoping, three-pass fuzzy context match,
  `*** End of File`); answer `apply_patch_call_output` with
  `status: completed|failed`.
- **code_interpreter**: `container: {type:auto, memory_limit 1g-64g,
  network_policy}` or container id; server-side execution; code streams via
  `response.code_interpreter_call_code.delta`; artifacts cited as
  `container_file_citation`, downloadable via
  `client.containers.files.content.retrieve` (containers idle out in 20
  min). (live) The API rejects `shell` + `code_interpreter` in one request:
  `mutually_exclusive_parameters`. Undocumented.
- **file_search**: `vector_store_ids`, filters, `ranking_options` (incl.
  hybrid_search); results via `include: ["file_search_call.results"]`;
  `file_citation` annotations. Store creation needs the
  `vector_store.write` key scope.
- **mcp**: `server_url` | `connector_id` (8 first-party connectors) |
  `tunnel_id`; `require_approval` gates calls with `mcp_approval_request`
  items answered by `mcp_approval_response` input items. (live) Full
  list-approve-call loop works against a public server.
- **computer** / **computer_use_preview**: GA computer-control tool
  (batched actions), needs a display driver.
- **tool_search**: server/client-side dynamic loading of deferred tools
  (`defer_loading: true`), gpt-5.4+.
- **skills**: versioned bundles attached to shell tool environments.

## Streaming

`stream=True` yields typed semantic events; every event carries
`sequence_number`. Families: lifecycle (`response.created/queued/
in_progress/completed/failed/incomplete`, top-level `error`), items
(`response.output_item.added/done`), content (`content_part`,
`output_text.delta/done`, `output_text.annotation.added`, `refusal`),
reasoning (`reasoning_summary_part/_text`, `reasoning_text`), and per-tool
(`function_call_arguments`, `web_search_call.*`, `file_search_call.*`,
`image_generation_call.*` incl. `partial_image`,
`code_interpreter_call_code.*`, `mcp_call_arguments`, `mcp_call.*`,
`mcp_list_tools.*`, `custom_tool_call_input.*`). shell/apply_patch have no
dedicated events, only generic item events. The final `response.completed`
event embeds the full Response including usage.
`client.responses.stream()` adds structured-output parsing helpers;
`retrieve(stream=True, starting_after=n)` resumes stored streams.

## Conversation state patterns

1. **Chain**: send only new items + `previous_response_id`; server replays
   history including reasoning; billed as input but cache-discounted.
2. **Stateless**: `store:false`, resend full history, echo reasoning items
   (encrypted content) back; the only ZDR-friendly pattern.
3. **Conversations API**: `client.conversations.create()` + `conversation=`;
   server appends items durably, no 30-day TTL. (live) Cross-turn recall
   works; observed no cache hits on conversation-expanded history in a
   2-turn probe, unlike chain mode.

## Live gotchas worth remembering

- SDK 2.44.0 type unions lag the server: `model_dump()` on fresh output
  items warns (e.g. web-search source `type: "api"`); serialize with
  `warnings=False`.
- gpt-5.1 works with web_search and image_generation despite both docs
  pages omitting it from their model lists (docs lag).
- `shell` + `code_interpreter` cannot coexist in one request.
- One partial image frame arrives even when `partial_images` is unset.
- A turn's tool loop re-sends the full prefix per call; with caching this
  costs ~10% of face value from the second call onward.
