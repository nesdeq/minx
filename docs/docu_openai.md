# The OpenAI API, in full (verified 2026-11-08; gpt-6.2 facts 2026-11-29)

Complete capability reference for the OpenAI platform. Sources:
developers.openai.com docs and API reference (platform.openai.com 301s
there), the `openai` 3.46.0 Python SDK source (2026-11-05, read from the
wheel), the `openai-agents` 0.24.0 wheel (2026-10-15), and live probing of
the production API. Facts observed live are tagged **(live)** and date from
the 2026-07-31 probe run, or carry their own date. What minx wires:
[docu_codebase.md](docu_codebase.md) section 11.

---

## 1. Platform map

| API | Transport | Purpose |
|---|---|---|
| **Responses** `/v1/responses` | HTTP + SSE, WebSocket | The primary API: text, reasoning, all tools, state |
| Chat Completions `/v1/chat/completions` | HTTP + SSE | Still supported; Responses is recommended for new projects |
| Conversations `/v1/conversations` | HTTP | Durable server-side threads for Responses |
| Decisions `/v1/decisions` | HTTP | Many classification questions over one input, gpt-6-luna |
| Agents API `/v1/agents/sessions` | HTTP | Beta: OpenAI-run agent harness with durable sessions |
| Live `/v1/live/sessions` | WebRTC, WebSocket, SIP | Full-duplex voice sessions (gpt-live-1) |
| Realtime | WebSocket, SIP | Speech-to-speech (`gpt-realtime-2.1`), translation, transcription |
| Images `/v1/images` | HTTP | Direct generation/edit outside the tool loop |
| Audio | HTTP | Transcription; TTS and translations are deprecated |
| Embeddings, Files, Uploads, Batches, Moderations, Models | HTTP | Classic platform services |
| Vector stores, Containers, Skills, Webhooks, Admin | HTTP | Tool backends, webhook endpoints, org management |
| Fine-tuning, Evals | HTTP | Winding down; Evals shuts down 2026-11-30 |

OpenAI's own decision rule: call the **Responses API directly** when one
model call plus tools and application-owned logic is enough; adopt the
**Agents SDK** when a framework in your process should own orchestration
(handoffs, sessions, guardrails, tracing); use the **Agents API** when
OpenAI should run the harness (managed Codex harness, saved sessions,
compaction, subagents). A chat CLI is the first case.

---

## 2. Models (November 2026)

Prices in USD per 1M tokens: input / cached input / output, at the
standard tier for prompts of at most 272K input tokens.

| Model | Context | Max out | Price | reasoning_effort | Cutoff |
|---|---|---|---|---|---|
| gpt-6.2-astra (flagship) | 1,050,000 | 128,000 | 8.00 / 0.40 / 40.00 | no none | 2026-05-18 |
| gpt-6.2-sol | 1,050,000 | 128,000 | 2.00 / 0.10 / 10.00 | no none | 2026-06-01 |
| gpt-6-astra | 1,050,000 | 128,000 | 10.00 / 1.00 / 50.00 | low..max; no none | 2026-04-30 |
| gpt-6.1-sol | 1,050,000 | 128,000 | 2.00 / 0.10 / 10.00 | low..max, medium default; no none | 2026-04-30 |
| gpt-6.1-terra | 1,050,000 | 128,000 | 1.00 / 0.05 / 5.00 | none..max, medium default | 2026-06-01 |
| gpt-6-sol | 1,050,000 | 128,000 | 2.00 / 0.20 / 10.00 | none..max, medium default | 2026-04-20 |
| gpt-6-luna | 1,050,000 | 128,000 | 0.10 / 0.01 / 0.50 | none..max, medium default | 2026-05-18 |
| gpt-5.6-sol | 1,050,000 | 128,000 | 5.00 / 0.50 / 30.00 | none..max, medium default | 2026-02-16 |
| gpt-5.6-terra | 1,050,000 | 128,000 | 2.00 / 0.20 / 12.00 | none..max, medium default | 2026-02-16 |
| gpt-5.6-luna | 1,050,000 | 128,000 | 0.20 / 0.02 / 1.20 | none..max, medium default | 2026-02-16 |
| gpt-5.5 | 1,050,000 | 128,000 | 5.00 / 0.50 / 30.00 | none..xhigh, medium default | 2025-12-01 |
| gpt-5.5-pro | 1,050,000 | 128,000 | 30.00 / n/a / 180.00 | medium..xhigh, high default | 2025-12-01 |
| gpt-5.4 | 1,050,000 | 128,000 | 2.50 / 0.25 / 15.00 | none..xhigh, none default; tool_search | 2025-08-31 |
| gpt-5.4-mini | 400,000 | 128,000 | 0.75 / 0.075 / 4.50 | | |
| gpt-5.4-nano (deprecated) | 400,000 | 128,000 | 0.20 / 0.02 / 1.25 | | |
| gpt-5.4-pro | 1,050,000 | 128,000 | 30.00 / n/a / 180.00 | medium..xhigh, medium default | |
| gpt-5.2 | 400,000 | 128,000 | 1.75 / 0.175 / 14.00 | none..xhigh, none default | 2025-08-31 |
| gpt-5.2-pro | 400,000 | 128,000 | 21.00 / n/a / 168.00 | medium..xhigh | |
| gpt-5.1 (deprecated) | 400,000 | 128,000 | 1.25 / 0.125 / 10.00 | **none default**; low/medium/high; no minimal/xhigh | 2024-09-30 |
| gpt-5.3-codex (deprecated) | | | 1.75 / 0.175 / 14.00 | low..xhigh; Responses-only | |
| gpt-5-pro (deprecated) | 400,000 | 272,000 | 15.00 / n/a / 120.00 | high only; Responses-only | |
| chat-latest | 400,000 | | 5.00 / 0.50 / 30.00 | not recommended for API use | 2026-04-20 |

Rates beyond the table:

- Cache writes (gpt-5.6 and later): a 30m write costs 1.25x uncached input,
  a 12h write 2.5x (12h on the Responses API only). Per 1M, 30m / 12h:
  6.2-astra 10.00 / 20.00, 6.2-sol 2.50 / 5.00, 6-astra 12.50 / 25.00,
  6.1-sol 2.50 / 5.00, 6.1-terra 1.25 / 2.50, 6-sol 2.50 / 5.00, 6-luna
  0.125 / 0.25, 5.6-sol 6.25 / 12.50, 5.6-terra 2.50 / 5.00, 5.6-luna
  0.25 / 0.50. Cached reads cost 10% of input, 5% on gpt-6.2-astra,
  gpt-6.2-sol, gpt-6.1-sol and gpt-6.1-terra.
- Prompts over 272K input tokens bill 2x input and cache rates and 1.5x
  output for the whole request on the gpt-6, gpt-6.1, gpt-6.2, gpt-5.6,
  gpt-5.5 and gpt-5.4 families and their pro variants.
- Batch and Flex bill 50% of Standard, Fast 2x, Ultrafast 6x (gpt-6-astra
  and gpt-6.1-sol; gpt-6.2-astra and gpt-6.2-sol 3x through 2027-02-28, 6x
  from 2027-03-01). Flex is unavailable on the gpt-6.2 models, and new models
  will not get it. Background requests on gpt-6.2, gpt-6.1-terra and
  gpt-6-luna bill 30% below Standard in the 2-hour completion window and 40%
  below in the 8-hour one (public beta). The gpt-5.6-sol rates in this
  section date from 2026-12-14, after its promotion ended. Regional
  processing (data residency) and FedRAMP endpoints add 10% for models
  released from 2026-03-05.
- The gpt-6, gpt-6.1, gpt-6.2 and gpt-5.6 models take 922,000 input tokens
  at most; gpt-5.4-mini and -nano 272,000. gpt-6-astra shipped 2026-09-03,
  gpt-6-sol and -luna 2026-09-22, gpt-6.1-sol 2026-09-29, gpt-6.1-terra
  2026-10-26, gpt-6.2-astra and -sol 2026-11-17. Amazon Bedrock serves
  gpt-6-astra, gpt-6.1-sol and gpt-6.1-terra as `openai.<id>`; Google Cloud
  has them and the gpt-6.2 models in private preview.
- Usage tiers are Build, Launch and Grow (three tiers since 2026-10-06). For
  gpt-6.2-astra, gpt-6.2-sol, gpt-6-astra, gpt-6.1-sol and gpt-6.1-terra:
  5,000 RPM / 1M TPM, 10,000 / 4M, 15,000 / 40M.
- gpt-5.2-pro is served and streams on the Responses API (live 2026-09-30).

Access-controlled models:

- gpt-6-cyber (2026-11-05): Daybreak Red plus model approval; 1,050,000
  context, 922,000 input, 128,000 out; 20.00 / 2.00 / 100.00, writes 25.00
  (30m) / 50.00 (12h); no long-context rate listed; Chat Completions and
  Responses, no Batch.
- gpt-5.6-cyber: Daybreak Red; 400,000 context, 272,000 input;
  12.50 / 1.25 / 75.00; Responses-only. gpt-5.5-cyber: existing customers,
  12.50 / 1.25 / 75.00.
- gpt-6-rosalind (2026-10-30): 15.00 / 1.50 / 75.00; gpt-rosalind-research
  and gpt-rosalind-discovery: 5.00 / 0.50 / 25.00; trusted-access program.
- gpt-6-astra-law: 10.00 / 1.00 / 50.00, promotional through 2026-12-31.

Also current: image models gpt-image-2.6-sunburst and -flare (2026-11-04,
Images API only), gpt-image-2.5-sunburst and -flare (2026-09-08), gpt-image-2
(2026-04-21), and gpt-image-1.5, gpt-image-1-mini and chatgpt-image-latest
until 2026-12-01; voice gpt-live-1, gpt-realtime-2.1 and -mini,
gpt-transcribe, gpt-live-transcribe, gpt-realtime-translate,
gpt-realtime-whisper; `gpt-5-search-api` (Chat Completions web search, 200k
context, 1.25 / 0.125 / 10.00); text-embedding-3-small (0.02) and -large
(0.13); omni-moderation-latest (free). `gpt-5.1-mini` stays in the SDK model
enum as "Not a supported model ID. Retained for SDK compatibility."

Parameter compatibility rules:

- gpt-5.1 and later: `temperature`, `top_p`, `logprobs` are honored **only
  when reasoning effort is none**; `minimal` effort is gpt-5-era only. With
  `reasoning` omitted altogether, `temperature` is a 400 on the gpt-6 family
  and accepted on gpt-5.1 and gpt-5.4, so only an explicit effort `none` is
  safe everywhere (live 2026-09-30).
- gpt-5.6 extends the effort scale with `max`, and defaults
  `reasoning.context` to `all_turns` (earlier models default to
  `current_turn`; gpt-6.1-sol supports `all_turns`), so prior turns'
  reasoning renders into each new sample wherever the request carries
  history. Reasoning reuse works only within a model family. The response
  echoes the effective value. `reasoning.mode` takes `standard` or `pro` on
  the gpt-5.6 and gpt-6 families and bills pro at standard token rates.
- gpt-6 keeps `max`. gpt-6-astra (400 `unsupported_value`) and gpt-6.1-sol
  do not take `none`; gpt-6-sol, gpt-6-luna and gpt-6.1-terra take `none`
  through `max`; none of them take `minimal` (live 2026-09-22).
  gpt-6.2-astra and gpt-6.2-sol reject `none` too, and take no
  `temperature`, `top_p` or `top_logprobs` at any effort.
- Tool calling on Chat Completions: gpt-6.2-astra, gpt-6.2-sol,
  gpt-6-astra, gpt-6.1-sol and gpt-6.1-terra need the Responses API for any
  tool calling; from gpt-5.4 on (gpt-6-sol and gpt-6-luna included), Chat
  Completions calls tools only at effort `none`. The Responses API has no
  such limit.
- `minimal` also refuses `web_search` and `image_generation` in the same
  request: the 400 names the tools before it reaches the effort value (live
  2026-09-22).
- `detail` on an `input_image` part takes `low`, `high`, `auto` or `original`
  (gpt-5.4 and later). On gpt-6-astra, gpt-5.6 and gpt-5.5, `auto` and an
  omitted `detail` both behave as `original`; on gpt-5.4 they behave as
  `high`. Section 10 has the vision limits.
- o-series: omit `temperature`, `top_p`, penalties, `logit_bias`,
  `max_tokens` entirely (use `max_output_tokens`); no parallel tool calls.
- Models before gpt-5.1 default to `medium` effort and reject `none`.

Deprecations. Notice periods: GA models at least 6 months, specialized
variants at least 3 months, previews about 2 weeks. `GET /v1/models` returns
each model's `shutdown_date` (yyyy-mm-dd or null).

- Gone: the legacy GPT snapshots (gpt-3.5-turbo, gpt-4, gpt-4-turbo,
  `gpt-4.1-nano`, `gpt-4o-2024-05-13`), o1, o1-pro, o3-mini, `o4-mini` and
  `gpt-image-1` (2026-10-23), `gpt-5.4-cyber` (2026-10-01),
  `gpt-3.5-turbo-instruct`, babbage-002 and davinci-002 (2026-09-28), the
  Videos API and Sora 2 (2026-09-24), the Assistants API (2026-08-26),
  `gpt-5.2-chat-latest` and `gpt-5.3-chat-latest` (2026-08-10),
  `gpt-5.1-chat-latest`, the gpt-5.1-codex family, `gpt-5.2-codex`,
  `computer-use-preview`, `gpt-4o-search-preview` and the deep-research
  variants (2026-07-23), dall-e-2/3 and the Realtime beta (2026-05-12),
  `codex-mini-latest` and the legacy `local_shell` tool (2026-02-12).
- Shutting down: `/v1/prompts` and reusable prompt objects, the Evals
  platform (read-only since 2026-10-31) and Agent Builder on 2026-11-30;
  `gpt-image-1-mini`, `gpt-image-1.5` and `chatgpt-image-latest` on
  2026-12-01; gpt-5, gpt-5-mini, gpt-5-nano, gpt-5-pro, o3 and o3-pro on
  2026-12-11; tts-1, tts-1-hd and gpt-4o-mini-tts (to gpt-realtime-2.1-mini)
  and new fine-tuning jobs on 2027-01-06; gpt-4o, gpt-4o-mini, gpt-4.1 and
  gpt-4.1-mini (to gpt-6-luna) on 2027-01-14; the legacy audio and realtime
  models on 2027-01-20; `gpt-5.5-cyber-preview` on 2027-02-01; whisper-1,
  the gpt-4o-transcribe family and `/v1/audio/translations` on 2027-02-26;
  gpt-5.1 and gpt-5.3-codex (to gpt-6-sol) and gpt-5.4-nano (to gpt-6-luna)
  on 2027-04-01.

---

## 3. Responses API: request surface

`client.responses.create(**params)`. Every parameter, current semantics:

| Param | Semantics |
|---|---|
| `model` | Any model id; Responses-only ids exist (gpt-5.4-pro, gpt-5.2-pro, gpt-5-pro, gpt-5.3-codex, gpt-5.6-cyber) |
| `input` | String (shorthand for one user message) or item array: messages with `input_text` / `input_image` / `input_file` parts, tool output items, `item_reference {id}`, `configuration_update`, `additional_tools`, echoed output items |
| `instructions` | System/developer message, a string. NOT inherited across `previous_response_id` chains; resend every call. From gpt-6.2 on it renders after `input`, beyond every cache breakpoint, and bills at the uncached rate on every request; a `developer` message first in `input` is where cacheable instructions go |
| `previous_response_id` | Server replays the full prior thread (reasoning included). Mutually exclusive with `conversation` |
| `conversation` | Conversation id or `{id}`; server prepends stored items and appends this turn's items after completion |
| `store` | Default true, kept at least 30 days; false for stateless/ZDR flows (ZDR orgs get false enforced) |
| `stream`, `stream_options` | SSE semantic events; `{include_obfuscation}` |
| `background` | Async execution; poll, `cancel()`, re-stream via `retrieve(stream=True, starting_after=n)`; not over WebSocket |
| `reasoning` | `{effort: none..max, summary: auto\|concise\|detailed, context: auto\|current_turn\|all_turns, mode: standard\|pro}` (`generate_summary` deprecated) |
| `text` | `{verbosity: low\|medium\|high, format: {type: text} \| {type: json_schema, name, schema, strict, description} \| {type: json_object}}` |
| `max_output_tokens` | Includes reasoning and formatting tokens. (live 2026-09-30) 15 is rejected as below the minimum, 16 accepted |
| `max_tool_calls` | Cap across built-in tool calls in one response; unsupported with `multi_agent` |
| `include` | `file_search_call.results`, `web_search_call.results`, `web_search_call.action.sources`, `message.input_image.image_url`, `computer_call_output.output.image_url`, `code_interpreter_call.outputs`, `reasoning.encrypted_content`, `message.output_text.logprobs` |
| `parallel_tool_calls` | Default true; false allows zero or one call; built-in tools never batch with parallel function calls (gpt-5 and later); unsupported at gpt-5 `minimal` effort and on o-series; never with custom tools |
| `tool_choice` | `auto` / `none` / `required` / forced `{type: function\|custom\|mcp\|image_generation\|shell\|apply_patch\|programmatic_tool_calling\|..., name?}` / `{type: allowed_tools, mode: auto\|required, tools: [...]}` |
| `tools` | Section 7 |
| `prompt` | Stored prompt template `{id, version, variables}`; `/v1/prompts` and reusable prompt objects shut down 2026-11-30 |
| `prompt_cache_key` | Cache routing hint before gpt-5.6, accounting only from gpt-5.6 on; replaces `user` (section 5) |
| `prompt_cache_retention` | `in_memory` or `24h`; deprecated in favor of `prompt_cache_options.ttl` (section 5) |
| `prompt_cache_options` | gpt-5.6+: `{mode: implicit\|explicit, ttl: 30m\|12h, prewarm, comparison_response_id}` (section 5) |
| `safety_identifier` | Hashed end-user id, max 128 chars (abuse attribution) |
| `service_tier` | `auto` / `default` / `flex` / `scale` / `priority` / `fast` / `ultrafast`. `auto` uses the project setting (default `default`). `fast` and `priority` both select Fast mode; gpt-5.6 and earlier report `priority` back either way, models with a dedicated Fast tier report `fast`. Fast mode carries prompts over 272K tokens on the gpt-5.6 family. Scale Tier is separate purchased quota; the Responses API rejects `scale` on every model probed, gpt-5.1 through gpt-6, listing `auto`, `default`, `fast`, `flex` and `priority` as supported (live 2026-09-22 and 2026-09-30), and points gpt-5.6 and later at Reserved Tier instead. `ultrafast` serves gpt-6-astra and gpt-6.1-sol to all API users, and gpt-6.2-astra and gpt-6.2-sol under US data residency only (separate rate limits; the SDK docstring still says access-controlled, gpt-5.6-sol only), and reports `service_tier=ultrafast`. `flex` is unavailable on gpt-6.2-astra and gpt-6.2-sol. Projects can be restricted to a set of tiers (400 `invalid_request_error`, param `service_tier`) |
| `multi_agent` | Beta: `{enabled, max_concurrent_subagents (default 3)}`, a root agent spawning subagents in parallel. GPT-6.2 Astra and Sol, GPT-6.1 Sol and all gpt-5.6 models. Needs `responses_multi_agent=v1` in the SDK `betas` argument or the `OpenAI-Beta` header (header only on WebSocket connections). Typed under `client.beta.responses`. Adds `multi_agent_call`, `multi_agent_call_output` and `agent_message` items, driven by hosted actions (`spawn_agent`, `send_message`, `followup_task`, `wait_agent`, `interrupt_agent`, `list_agents`) the client must NOT answer. Turns on server-side compaction per agent; no `/responses/compact`, `reasoning.summary` or `max_tool_calls`; works with `store: false`. WebSocket clients deliver tool outputs mid-run with `response.inject` |
| `access_programs` | `{cyber: standard\|daybreak_blue\|daybreak_red}`. Allowed values depend on the model and org approval; from gpt-6.1-terra on an omitted value means `standard`. 400 `invalid_access_program` / `unsupported_access_program`, 403 `access_program_not_enabled` |
| `image` | `{context_compression: auto\|enabled\|disabled}`, request-level image options |
| `moderation` | `{model, policy: {input, output: {mode: score\|block}}}`, e.g. omni-moderation-latest on input and output; the response carries both results (section 10) |
| `metadata` | 16 pairs, key <= 64 chars, value <= 512 chars |
| `temperature`, `top_p`, `top_logprobs` | Model-conditional (section 2); `top_logprobs` 0..20 |
| `context_management` | `[{type: compaction, compact_threshold >= 1000}]`, server-side auto-compaction; incompatible with `configuration_update` items and steering |
| `truncation` | `auto` drops items from the front when the input overflows the window; `disabled` (default) fails with a 400 |
| `user` | **Deprecated**, split into `safety_identifier` + `prompt_cache_key` |

Mid-conversation settings (GPT-6 and later, standard single-agent mode): a
`configuration_update` input item `{type, reasoning?: {effort}, text?:
{format: text | json_schema}}` placed before the next user message changes
effort or output format from that point on. Keep the request-level values
unchanged so the cached prefix stays valid; the response still reports the
request-level values. An update replaces the whole format and persists
across turns; replays keep each update in its position. Not with automatic
compaction or `truncation`; `/responses/compact` rejects such histories, so
compact explicitly with a `compaction_trigger` item, then restate each
changed setting.

Resource methods beyond `create`:

- `retrieve(id, include, include_obfuscation, starting_after, stream)`,
  `delete`, `cancel` (background responses only).
- `parse` (structured outputs into pydantic; `text_format` sets the schema,
  `parse_as` parses into a type without setting it, for formats set by
  `configuration_update`).
- `stream` (helper manager; `stream(response_id=..., starting_after=...)`
  resumes a background stream).
- `compact(model, input, instructions, previous_response_id, image,
  prompt_cache_key, prompt_cache_options, prompt_cache_retention,
  service_tier)`: returns the full next context window (user messages plus
  one compaction item); its `service_tier` literal leaves out `scale` and
  `ultrafast`.
- `input_tokens.count`: pre-flight token counting over the create payload,
  formatting tokens included; quirk: accepts a `personality` param
  (`friendly`, `pragmatic`, or any string of at most 64 chars) that create
  lacks.
- `input_items.list(after, include, limit 1..100 default 20, order asc|desc,
  default desc)`.
- `connect`: a persistent Responses WebSocket (needs `openai[realtime]`).

WebSocket mode (`client.responses.connect()`):

- `response.create` events mirror the create body minus `stream` and
  `background`, plus `stream_id` and `generate: false` (a warmup that returns
  a response id to chain from).
- `stream_id` lanes (1 to 256 chars of `[A-Za-z0-9_.-]`, WebSocket only):
  same lane is FIFO, different lanes run concurrently.
- Limits: up to 16 responses in flight per connection (more queue), up to 32
  named lanes, connections end after 60 minutes
  (`websocket_connection_limit_reached`).
- `previous_response_id` resolves from a connection-local in-memory cache,
  so it works under `store: false` and ZDR. An uncached id under
  `store: false` is `previous_response_not_found`; resend with
  `previous_response_id: null` and the full input. A same-lane 4xx/5xx
  evicts the referenced id. Other errors: `invalid_stream_id`,
  `websocket_stream_limit_reached`.
- About 40% faster for rollouts of 20+ tool calls. Compact over HTTP, then
  start a new chain.
- SDK: `connect(on_reconnecting=..., max_retries=5, initial_delay=0.5,
  max_delay=8.0, max_queue_size=1_048_576)`. It reconnects only when
  `on_reconnecting` is given; `send()` before entering queues up to
  `max_queue_size` bytes; `on/off/once/dispatch_events` handlers raise
  `OpenAIError` on an unhandled `error` event.

Steering (GPT-6 family, WebSocket only):

- Send `response.steer {previous_response_id, input}` after
  `response.created`; the input is a string or user messages, which may
  carry text, images and files. Do not send `stream_id`: the target
  response picks the lane.
- `response.steer.accepted` means the server holds the input, not that it
  applied it. The successor's `response.created` is the commit point.
- The active response may end `response.incomplete` with
  `incomplete_details.reason: steered`; the server then creates a successor
  that inherits its settings. A normal completion can also be followed by
  an automatic successor.
- When a client tool output or approval is due, `response.steer.pending
  {required_input}` follows `response.completed`. Send one explicit
  `response.create` per parent with the same `previous_response_id` and
  lane; the queued input is prepended. Do not rerun tools or resend the
  steer.
- `response.steer.failed` returns uncommitted input. Errors:
  `invalid_input`, `steering_not_supported`, `response_not_found`,
  `too_many_pending_steers`.
- Not for conversation-bound or auto-compacting responses. Queued input
  lives only on the connection.

Request errors worth handling:

- 400 `invalid_request_error` on `service_tier` (project or org tier policy;
  `fast` is evaluated as `priority`, and `auto` can resolve to a disallowed
  tier).
- 401 for an IP outside the allowlist.
- 429:
  - `rate_limit_error`: follow `Retry-After`.
  - `slow_down`: Fast-mode ramp above 1M TPM by more than 50% per 15
    minutes.
  - Billing errors, which may still carry type `insufficient_quota`; do not
    retry these: `credit_balance_exhausted`,
    `organization_spend_limit_exceeded`, `project_spend_limit_exceeded`,
    `organization_usage_limit_exceeded`.
- 503 `server_is_overloaded`, with `Retry-After`.

The Python SDK maps 429 to `RateLimitError` and 503 to
`InternalServerError`; inspect `error.code`.

---

## 4. Response object and conversation state

Response fields:

- `id`, `status` (`completed` / `failed` / `in_progress` / `cancelled` /
  `queued` / `incomplete`), `error {code, message}`.
- `incomplete_details {reason: max_output_tokens | max_messages |
  content_filter | steered}`.
- `output` (item array), `output_text` (SDK convenience concatenation),
  `completed_at`, and an echo of the request params.
- `service_tier` actually served, `access_programs` (null when standard by
  omission), `image`.
- `moderation {input, output}` (each a `moderation_result` or `{type: error,
  message}`).
- `prompt_cache_options` echo, `prompt_cache_diagnostics` (section 5).
- `tool_usage {image_gen {tokens}, web_search {num_requests}}`.
- `usage`:
  - `input_tokens`;
  - `input_tokens_details {cached_tokens, cache_write_tokens,
    cache_write_tokens_details {ttl_30m_tokens, ttl_12h_tokens}}`;
  - `output_tokens`, `output_tokens_details.reasoning_tokens`;
  - `total_tokens`.

`cached_tokens` excludes tokens charged as writes, so ordinary input is
input minus cached minus writes. Output usage counts non-visible formatting
tokens, so `output_tokens` can exceed the visible text with zero reasoning
tokens. `ResponseUsage` in SDK 3.46 has no `compute_units` field.

Output item types:

- Messages and reasoning: `message` (content `output_text` with
  `annotations` + `logprobs`, or `refusal`; `phase: commentary |
  final_answer` on gpt-5.4/5.5 tool flows), `reasoning` (summary, optional
  raw content, `encrypted_content`).
- Function and custom tools: `function_call`, `function_call_output`,
  `custom_tool_call`, `custom_tool_call_output`.
- Hosted tools: `web_search_call`, `file_search_call`,
  `image_generation_call`, `code_interpreter_call`.
- Shell, patch and computer: `shell_call`, `shell_call_output`,
  `local_shell_call`, `local_shell_call_output`, `apply_patch_call`,
  `apply_patch_call_output`, `computer_call`, `computer_call_output`.
- MCP: `mcp_call`, `mcp_list_tools`, `mcp_approval_request`,
  `mcp_approval_response`.
- Programs and tool search: `program`, `program_output`, `tool_search_call`,
  `tool_search_output`, `additional_tools`.
- `compaction`.
- The beta multi-agent trio: `multi_agent_call`, `multi_agent_call_output`,
  `agent_message`. These live in the beta types, not the stable union.

Every output item can be echoed back verbatim as an input item.

The three official state patterns:

1. **Chain**: send only new items + `previous_response_id`. Server replays
   history; all replayed tokens bill as input (cache-discounted). Responses
   persist 30 days.
2. **Stateless**: `store: false`, resend full history each call, echo ALL
   output items back including reasoning items. Reasoning items carry
   `encrypted_content` by default under `store: false` or ZDR; the
   `reasoning.encrypted_content` include value is still accepted. The
   ZDR-compatible pattern. (live) Reasoning-item passback with encrypted
   content works.
3. **Conversations API**: `client.conversations.create()` (seed <= 20 items,
   metadata) then `conversation=conv_...`. Items CRUD via
   `conversations.items.*`. Conversation items have no 30-day TTL. (live)
   Cross-turn recall works; a 2-turn probe showed 0 cached tokens on
   conversation-expanded history, unlike chain mode.

Compaction: server-side via `context_management` (an encrypted compaction
item arrives in the stream; items before the latest compaction item may be
dropped when not chaining), or stateless via `responses.compact`, which
returns the whole next window (do not prune it; it must fit the model's
context).

The API drops a reasoning item when the model family changes or a less
capable model takes over (`model_mismatch`), or the organization or user
changes (`organization_mismatch`). From gpt-6.2 on it also drops one when
content before it is inserted or edited (`prefix_mismatch`; deleting whole
items or appending after it does not count) or when its `safety_identifier`
differs from the reusing request's (`end_user_mismatch`). The response's
`input_transformations` names each removal. Add tools mid-thread with an
`additional_tools` input item instead of changing `tools`.

---

## 5. Prompt caching

- Automatic on every request, no opt-in; the discount reaches 95%. Cached
  tokens count toward TPM limits. Caches are not shared across
  organizations or regional processing boundaries. ZDR-compatible; KV
  retention 24h at most.
- Routing: a hash of the initial tokens after hidden content, tools
  included (the length varies by model). One prefix+key combination above
  about 15 requests/minute overflows to other machines.
- `prompt_cache_key`:
  - Before gpt-5.6 it steers routing; cache identity is the prefix itself.
    (live, gpt-5.1) Different processes with different keys but the same
    prefix hit each other's cache.
  - From gpt-5.6 on, routing is automatic and the key only separates cache
    accounting, which also stops cache-hit probing across keys.
- A cache hit needs a byte-exact prefix: instructions, tool definitions
  (identical bytes, identical order), schemas, images, history ordering.
  Settings that move the prefix: `model`, `tools`, `parallel_tool_calls`,
  `text.format`, `reasoning.effort`, `text.verbosity`,
  `context_management`. Keep `tools` stable with `tool_choice: none`,
  `allowed_tools`, tool-search `defer_loading` or `additional_tools` items,
  and change effort or format with `configuration_update` items.
- Before gpt-5.6:
  - Writes are free.
  - The minimum cacheable prefix varies with request settings (tools,
    images, schemas, effort, verbosity), and `cached_tokens` rounds down to
    a multiple of 128.
  - gpt-5.5 and gpt-5.5-pro place implicit breakpoints every 2,048 tokens
    and retain 24h only.
- gpt-5.6 and later (`prompt_cache_options`):
  - `mode: implicit` (default): one automatic breakpoint at the end of the
    latest eligible message (a user message, the last tool response of a
    consecutive group, the last developer message of the initial developer
    block), plus any explicit ones.
  - `mode: explicit`: only `prompt_cache_breakpoint {mode: explicit, ttl?}`
    markers on content blocks count. With none, the request neither caches
    nor pays for writes.
  - Up to 4 writes per request; the implicit breakpoint takes one slot.
  - Matching considers the first 2 and the latest 50 explicit breakpoints.
    In implicit mode it also considers the implicit breakpoint, up to 20
    earlier eligible message endings, and the end of the initial developer
    block. The SDK 3.46 docstring still says "latest 80 breakpoints, no
    content-block lookback limit".
  - Matching is exact at breakpoints only, with no fallback to the longest
    unmarked prefix, so a prompt whose tail moves can report `cached_tokens`
    0 while most of its bytes are unchanged.
  - Minimum 1,024 visible input tokens; `cached_tokens` reports the exact
    boundary, excluding hidden tokens.
  - `additional_tools` items reject breakpoints. Top-level `instructions`
    cannot hold one; put it on a developer `input_text` part.
  - From gpt-6.2 on, top-level `instructions` render after `input`, so they
    are never cached and bill uncached on every request, and changing them
    between turns leaves the earlier prefix reusable. Stable instructions
    cache as a `developer` message first in `input`.
- Lifetime:
  - `ttl` is a minimum lifetime: `30m` (default) or `12h` (Responses API
    only); a breakpoint's own `ttl` overrides it.
  - `prompt_cache_retention` (`in_memory` or `24h`) is deprecated. It is a
    maximum retention, independent of `ttl`. gpt-5.5, gpt-5.5-pro and later
    accept only `24h`. On older models taking both, non-ZDR orgs default to
    `24h` and ZDR orgs to `in_memory`.
  - `in_memory` lasts 5 to 10 minutes idle, 1h at most; `24h` typically
    about 30 minutes, 24h at most.
- `prewarm: true` writes the cache without generating output (it overrides
  `generate: false`).
- Billing (gpt-5.6 and later): a write bills 1.25x (30m) or 2.5x (12h) the
  uncached input rate as its total rate, not a surcharge; reads bill 0.1x,
  0.05x on gpt-6.2-astra, gpt-6.2-sol, gpt-6.1-sol and gpt-6.1-terra. Usage
  fields: section 4; Chat Completions spells them
  `prompt_tokens_details.cached_tokens` / `cache_write_tokens`. The discount
  applies to server-expanded chain history too.
- Diagnostics (gpt-5.6+, GA 2026-09-08, free):
  - Request: `prompt_cache_options.comparison_response_id`.
  - Response: `prompt_cache_diagnostics {type: cache_hit | cache_miss |
    comparison_response_not_found | unavailable, reason,
    comparison_reusable_tokens, cache_missed_tokens}`.
  - Reasons: `model_changed`, `prompt_cache_key_changed`,
    `service_tier_changed`, `tools_changed`, `text_format_changed`,
    `reasoning_effort_changed`, `verbosity_changed`, `context_compacted`,
    `input_changed`.
  - On streams, read it from `response.completed`.
- A Prompt Caching dashboard (2026-08-20) reports hit rate over time, reads
  per write, and the cache-read/cache-write/uncached token split, filterable
  by model and service tier.
- Best practices: durable content first, append-only history, stable tool
  arrays, one key per session/user.

---

## 6. Streaming

`stream=True` yields typed semantic events, each with `sequence_number`.
The `openai` SDK offers the raw iterator (canonical) and a
`responses.stream()` manager adding `get_final_response()` and structured
output parsing.

Event catalog:

- Lifecycle: `response.created`, `response.queued`, `response.in_progress`,
  `response.completed`, `response.failed`, `response.incomplete` (each
  carries the full Response snapshot), top-level `error {code, message,
  param}`.
- Items: `response.output_item.added` / `.done` (full item + output_index).
- Message content: `response.content_part.added` / `.done`,
  `response.output_text.delta` / `.done`,
  `response.output_text.annotation.added`,
  `response.refusal.delta` / `.done`.
- Reasoning: `response.reasoning_summary_part.added` / `.done`,
  `response.reasoning_summary_text.delta` / `.done`,
  `response.reasoning_text.delta` / `.done` (raw CoT where exposed).
- Function/custom/MCP arguments:
  `response.function_call_arguments.delta` / `.done`,
  `response.custom_tool_call_input.delta` / `.done`,
  `response.mcp_call_arguments.delta` / `.done`.
- Tool progress:
  - `response.web_search_call.in_progress` / `.searching` / `.completed`;
    `response.file_search_call.*` (same trio).
  - `response.image_generation_call.in_progress` / `.generating` /
    `.partial_image` (`partial_image_b64`, `partial_image_index`) /
    `.completed`.
  - `response.code_interpreter_call_code.delta` / `.done` plus
    `response.code_interpreter_call.in_progress` / `.interpreting` /
    `.completed`.
  - `response.mcp_call.in_progress` / `.completed` / `.failed`;
    `response.mcp_list_tools.*`.
- Shell: five dedicated events.
  - `response.shell_call_command.added` / `.delta` / `.done`: the command
    text as the model writes it, keyed by `command_index` + `output_index`.
  - `response.shell_call_output_content.delta` / `.done`: `{stdout, stderr}`
    deltas, then the final `output` list with its `outcome`. These report a
    hosted container's own execution; under a local `shell` environment the
    client produces the output, so only the command trio fires.
  - apply_patch still has **no dedicated events**: generic item events
    only, absent from the 3.46 union.
- Compaction: `response.compaction.compacting {item_id, output_index}`.
- Audio: `response.audio.delta` / `.done`, `response.audio.transcript.*`.
- Background streams can carry `keepalive` events whose sequence numbers
  are connection counters, not resume cursors. Resume a background stream
  (created with `stream: true`) with `starting_after`.
- Moderation results arrive with the final response, never with deltas;
  `prompt_cache_diagnostics` is read from `response.completed`.
- WebSocket-only: `response.steer.accepted` / `.pending` / `.failed`
  (section 3); multi-agent `response.inject.created` / `.failed`, and
  agent-attributed events carry a top-level `agent` (the final answer is the
  message from agent `/root` with `phase: final_answer`).

---

## 7. Tools

Declared in `tools[]`; the model decides invocation unless `tool_choice`
forces it.

### 7.1 Function calling
- Definition: flattened `{type: function, name, description, parameters,
  strict, defer_loading?, allowed_callers?, output_schema?, async?}`.
- Strictness: with `strict` omitted, Responses attempts strict
  normalization and falls back to non-strict, best-effort calling (the
  resolved tool shows `strict: false`); Chat Completions is non-strict by
  default; `strict: false` opts out.
- Strict mode needs `additionalProperties: false` everywhere and every
  property listed in `required`; optionality goes through nullable types
  (`["string", "null"]`). Fine-tuned models with parallel calls disable
  strict.
- Calls arrive as `function_call {call_id, name, arguments}` (arguments is a
  JSON string). Reply with `{type: function_call_output, call_id, output}`,
  where output is a string or an array of image/file content.
- With chains, send only the outputs + `previous_response_id`; with manual
  history, echo every output item (reasoning included) before the outputs.
- Namespaces: `{type: namespace, name, description, tools[]}`, with
  `defer_loading` on members for tool search.
- Aim for fewer than 20 functions up front.

### 7.2 Custom tools (freeform + grammar)
- Definition: `{type: custom, name, description, format: {type: text} |
  {type: grammar, syntax: lark|regex, definition}}`.
- Grammars run on LLGuidance; regex uses Rust syntax. Unsupported:
  lookarounds, lazy modifiers, terminal priorities, templates, imports other
  than `common`, `%declare`.
- Input arrives as raw text in `custom_tool_call.input`; reply with
  `custom_tool_call_output`. No parallel tool calling.

### 7.3 Web search
- Types: `{type: web_search}` (dated alias `web_search_2025_08_26`).
  `web_search_preview` is legacy: no filters or `return_token_budget`, and
  it ignores `external_web_access`.
- `search_context_size`: low/medium/high, default medium (not a token
  count); the search window is capped at 128k regardless of model.
- `user_location {type: approximate, country, city, region, timezone}`. An
  omitted or null value defaults to the United States; pass `{type:
  approximate}` with no fields to avoid that.
- `filters.allowed_domains` / `blocked_domains`: at most 100 each,
  schemeless, subdomains included, Responses only.
- `external_web_access: false` gives cache-only mode (default true).
- `return_token_budget: default|unlimited`: GPT-5+ reasoning web search
  only; null and numbers are rejected.
- Image results: `search_content_types: [text, image]` + `image_settings
  {max_results, caption}`, plus include `web_search_call.results` to get
  `results[]` of `image_result {image_url, source_website_url,
  thumbnail_url, caption}`. SDK 3.46's `WebSearchToolParam` lacks
  `blocked_domains`, `return_token_budget`, `search_content_types` and
  `image_settings`; send them as extra fields.
- `web_search_call.action`: `search {queries, sources}`, `open_page {url}`,
  or `find_in_page {pattern, url}` (the latter two on reasoning models).
- Citations arrive as `url_citation {url, title, start_index, end_index}`
  annotations; policy requires them visibly clickable. Include
  `web_search_call.action.sources` for every URL consulted (third-party
  feeds labeled oai-sports/oai-weather/oai-finance).
- Pricing: 10.00 per 1k calls plus content tokens at model rates (image
  search too). Legacy preview on non-reasoning models: 25.00/1k with free
  content tokens. gpt-4o-mini and gpt-4.1-mini bill a fixed 8,000-token
  block per call.
- Restrictions: unsupported at gpt-5 `minimal`; gpt-5.4 at `none` is
  degraded per docs. (live) Works on gpt-5.1 at default effort `none`;
  produces hidden reasoning tokens.

### 7.4 Image generation
- `{type: image_generation}` executing GPT Image models server-side. The
  tool guide names no default model; the SDK 3.46 docstring says
  `gpt-image-2`.
- Models in the tool: gpt-image-2.5-sunburst (precise editing),
  gpt-image-2.5-flare (fast), gpt-image-2, gpt-image-1.5, gpt-image-1-mini.
  GPT Image 2.6 features (complexity, markup edits, SVG, GIF) are Images API
  only.
- Params:
  - `action: generate|edit|auto` (default auto; `edit` without an image in
    context errors).
  - `size`: auto, 1024x1024, 1536x1024, 1024x1536. gpt-image-2 and 2.5 take
    any WxH with edges divisible by 16, aspect 1:3..3:1, at most 3840x2160,
    above 2560x1440 experimental, total pixels 655,360..8,294,400.
  - `quality: low|medium|high|auto`; 2.5 adds `xhigh|max`; default auto.
  - `output_format: png|webp|jpeg|gif|svg`, `output_compression 0..100`
    (default 100).
  - `background: transparent|opaque|auto`: transparent needs png or webp;
    preview on gpt-image-2, supported on 2.5.
  - `input_fidelity: low|high`: gpt-image-1.5 takes both, mini low only,
    default low; omit for gpt-image-2, which always runs high.
  - `moderation: auto|low`; `partial_images 0..3` (each partial +100 image
    output tokens; fewer may arrive).
  - `input_image_mask {file_id | image_url}` for inpainting.
  - `complexity: low|medium|high`: planning compute; overrides the outer
    `reasoning.effort`.
  - GIF `frame_count` (2..16, default 9) and `frame_duration_ms` (default
    200, 10 ms rounding); GIF output has no partials, mask or custom
    compression.
  - `svg {model, reasoning.effort}`: needs `output_format: svg`.
- Result: `image_generation_call {result: base64, revised_prompt, status,
  output_format, quality, size, background, action, svg_usage?, error?}`. A
  block arrives as `error.code: moderation_blocked` with optional
  `moderation_details {moderation_stage: input|output|unknown, categories}`.
- Multi-turn edits: chained state or an explicit `{type:
  image_generation_call, id}` input reference. Input images: `input_image`
  parts (URL, data URL or file id with purpose vision). Force the tool with
  `tool_choice: {type: image_generation}`. Put `safety_identifier` on the
  request, not the tool.
- Costs:
  - GPT Image 2 / 2.5 / 2.6 tokens: image in 8.00, cached 2.00, out 30.00;
    text in 5.00, cached 1.25. Cached image input is priced only through
    the Responses tool, and cached counts are not shown in usage.
  - Responses adds the mainline model's tokens.
  - Per-image output (1024x1024 low / medium / high): gpt-image-2
    0.006 / 0.053 / 0.211; gpt-image-1.5 0.009 / 0.034 / 0.133;
    gpt-image-1-mini 0.005 / 0.011 / 0.036.
  - Latency reaches 2 minutes.
- (live) Works on gpt-5.1; one partial frame arrives even with
  `partial_images` unset.

### 7.5 Shell
- Definition: `{type: shell, allowed_callers?, environment: {type: local,
  skills?} | {type: container_auto, file_ids?, memory_limit:
  1g|4g|16g|64g, network_policy: {type: disabled} | {type: allowlist,
  allowed_domains, domain_secrets}, skills?} | {type: container_reference,
  container_id}}`. Responses only.
- Local flow:
  - The model emits `shell_call {call_id, action: {commands: [str],
    timeout_ms?, max_output_length?}}`. `max_output_length` counts
    characters of combined stdout+stderr; there is NO working_directory or
    env on this action.
  - The client executes and replies `shell_call_output {call_id, output:
    [{stdout, stderr, outcome: {type: exit, exit_code} | {type: timeout}}],
    max_output_length?}`; echo `max_output_length` when present.
- Hosted containers execute server-side (both items appear in output):
  - Runtime: Debian 12, cwd `/mnt/data`, no TTY or sudo; Python 3.11, Node
    22.16, Java 17, PHP 8.2, Ruby 3.1, Go 1.23.
  - Network is off by default. A request allowlist must fit inside the
    org's dashboard allowlist; `domain_secrets` substitute `$NAME`
    placeholders through a sidecar, so the model sees only the placeholder.
  - Containers API: `create {name, memory_limit, expires_after, skills}`,
    files, delete.
- The legacy `local_shell` tool is retired (codex-mini-latest shut down
  2026-02-12).
- (live) Mutually exclusive with code_interpreter in one request: 400
  `mutually_exclusive_parameters`. Undocumented. (live 2026-09-30) A
  negative `exit_code` in `shell_call_output` is accepted.

### 7.6 apply_patch
- `{type: apply_patch, allowed_callers?}`. Emits `apply_patch_call {call_id,
  operation: {type: create_file|update_file|delete_file, path, diff?}}`
  with V4A diffs:
  - `+`/`-`/space line prefixes;
  - `@@ anchor` lines scoping a context-search cursor;
  - hunks located by fuzzy context match (exact, then rstrip, then strip);
  - `*** End of File` for tail-anchored hunks;
  - create_file diffs are all-`+` lines.
- Application is client-side; reply `apply_patch_call_output {call_id,
  status: completed|failed, output?}`, exactly one per call_id.
- Models: gpt-6.2-astra, gpt-6.2-sol, gpt-6-astra, gpt-6-sol, gpt-6-luna,
  gpt-6.1-sol, gpt-6.1-terra, gpt-6-cyber, the gpt-5.6 family and
  gpt-5.6-cyber, gpt-5.5, gpt-5.4 (mini and pro too), gpt-5.2; the gpt-5.1
  model page still lists it.
- Reference harness: the Agents SDK's `apply_diff`.

### 7.7 Code interpreter
- Definition: `{type: code_interpreter, allowed_callers?, container:
  "cntr_..." | {type: auto, file_ids?, memory_limit: 1g|4g|16g|64g
  (default 1g), network_policy?}}`. `auto` reuses an active container from
  a prior `code_interpreter_call` in context.
- Output: `code_interpreter_call {code, outputs: [{type: logs} | {type:
  image, url}], container_id}`, with outputs populated via `include:
  ["code_interpreter_call.outputs"]`; code streams as
  `response.code_interpreter_call_code.delta`.
- Generated files are cited as `container_file_citation {container_id,
  file_id, filename}` and downloadable via `GET
  /v1/containers/{id}/files/{fid}/content`
  (`client.containers.files.content.retrieve`).
- Containers idle out after 20 minutes and cannot be revived; any container
  operation refreshes `last_active_at`.
- Pricing (hosted shell too): 1g 0.03, 4g 0.12, 16g 0.48, 64g 1.92 per
  20-minute session per container; eligible sessions bill per minute with a
  5-minute minimum. 100 RPM per org.

### 7.8 File search
- Definition: `{type: file_search, vector_store_ids, max_num_results 1..50,
  filters (comparison eq/ne/gt/gte/lt/lte/in/nin or and/or compounds over
  attributes), ranking_options {ranker: auto|default-2024-11-15,
  score_threshold 0..1, hybrid_search {embedding_weight, text_weight}}}`.
- Emits `file_search_call {queries, status, results?}` (results via
  include; fields file_id, filename, score, text, attributes). Citations:
  `file_citation {file_id, filename, index}`.
- Backend: `client.vector_stores.create` (chunking_strategy, `expires_after
  {anchor: last_active_at, days}`, metadata), `files.upload_and_poll` and
  friends. Store creation needs the `vector_store.write` key scope.
- Pricing: 2.50 per 1k calls (Responses only); storage 0.10/GB/day after
  1 GB free. Rate limits: Build 500 RPM, Launch and Grow 1,000 RPM.

### 7.9 Remote MCP
- Definition: `{type: mcp, server_label, server_url | tunnel_id |
  connector_id, authorization?, headers?, server_description?,
  allowed_tools: [names] | {tool_names?, read_only?}, require_approval:
  always | never | {always: {tool_names?, read_only?}, never: {...}},
  defer_loading?, allowed_callers?}`.
  - `server_url`: Streamable HTTP or HTTP/SSE.
  - `tunnel_id`: Secure MCP Tunnel.
  - `connector_id`: deprecated for models released after 2026-09-01; older
    models keep it.
  - `authorization`: never stored or echoed; resend it every request.
  - Approval is required by default.
- First-party connectors: Dropbox, Gmail, Google Calendar, Google Drive,
  Microsoft Teams, Outlook Calendar, Outlook Email, SharePoint.
- Output items:
  - `mcp_list_tools {tools: [{name, input_schema, description,
    annotations}], error?}`: keep it in context to avoid re-listing each
    turn.
  - `mcp_call {name, arguments, output?, error?, approval_request_id?,
    status incl. calling}`: `error` carries protocol, tool and connectivity
    failures.
  - `mcp_approval_request {id, server_label, name, arguments}`, answered by
    input item `mcp_approval_response {approval_request_id, approve,
    reason?}`; each approval covers one call.
- No per-call fee, only tokens. Rate limits: Build 1,000 RPM, Launch and
  Grow 2,000 RPM. Keep public web search and private MCP lookups in separate
  requests (prompt injection).
- (live) The full list, approval, call and answer loop works against a
  public server, heavily cache-discounted.

### 7.10 Computer use
- Two paths: a function tool that takes a script to run (recommended for
  gpt-6-astra), or the GA `{type: computer}` tool.
- The tool batches `computer_call.actions[]` (click, double_click, drag,
  move, scroll, keypress, type, wait, screenshot; the first call may be a
  screenshot only). `status: completed` means generation finished; the app
  still executes.
- Reply: `computer_call_output {call_id, output: {type:
  computer_screenshot, image_url, detail: original}}`. Downscaled
  screenshots need coordinate mapping. Pending safety checks can stop a run.
- SDK helpers (openai 3.31.0+): `ComputerToolset` / `AsyncComputerToolset`
  (a driver with screenshot and action methods, `before_action`,
  `max_steps`), `BrowserToolset` (`openai.lib.browser`), `ResponsesToolRunner`
  (`openai.lib.responses_tool_runner`). Partner drivers: Browserbase, Browser
  Use, Daytona, E2B Desktop. An OpenAI-hosted browser exists only in the
  Agents API.
- The `computer-use-preview` model shut down on 2026-07-23; the legacy
  `computer_use_preview` tool type remains in the SDK union. Driving the
  tool requires a real display/browser driver.

### 7.11 Tool search (deferred tools)
- gpt-5.4 and later. `{type: tool_search}` plus `defer_loading: true` on
  functions (inside namespaces: on members, not the namespace) or on MCP
  servers. Prefer namespaces or MCP, with fewer than 10 functions per
  namespace.
- Hosted (`execution: server`): `tool_search_call {execution: server,
  call_id: null, status, arguments {paths}}`, then `tool_search_output
  {tools}`, then a `function_call` carrying a `namespace` field.
- Client (`execution: client`, with `description`, `parameters`): the model
  emits `tool_search_call {call_id, arguments}`; the app returns
  `tool_search_output {execution: client, call_id, status: completed,
  tools}`.
- Loaded tools append at the end of context, so the cache survives; changing
  the loaded set breaks the cache from that point. An `additional_tools`
  input item `{role: developer, tools[]}` makes tools available from its
  position.

### 7.12 Programmatic tool calling
- `{type: programmatic_tool_calling}`: the model writes JavaScript that
  OpenAI runs in a fresh isolated V8 per program. Top-level await; no
  Node.js, packages, network, filesystem, subprocesses, console or
  persistent state; output via `text(...)` / `image(...)`, tools via
  `tools.*`.
- The program calls the request's own tools in loops, branches and parallel,
  keeping intermediate results server-side instead of round-tripping each
  call through the client.
- Eligible tools opt in with `allowed_callers`: `["direct"]` or omitted =
  model-called only, `["programmatic"]` = program-only, both = either.
  Eligible types: function, custom, mcp (`require_approval` can pause the
  program), apply_patch, local and hosted shell, code_interpreter.
  Functions may declare an `output_schema` so generated code can rely on the
  shape of a JSON string output.
- Output items:
  - `program {call_id, code, fingerprint}`, where the fingerprint is opaque
    replay state;
  - `program_output {call_id, result, status: completed|incomplete}`;
  - ordinary `function_call` / `shell_call` / `apply_patch_call` items whose
    `caller` is `{type: program, caller_id}` naming the program.
- The client runs only its own calls and must echo `caller` back on the
  matching output, unchanged, or the program cannot resume; it never
  executes the JavaScript itself. Continue until a final message.
- Tool search runs at top level only; tools it loads become usable by later
  programs. Async tools cannot be called from programs.
- Works under `store: false` by replaying every item (program, reasoning,
  calls, outputs, program_output). ZDR-supported without a container (ZDR
  enabled on the org or project; `store: false` alone is not ZDR).
- gpt-5.6 and later.

### 7.13 Skills
- Not a standalone tool: a skill is a directory with a `SKILL.md` (front
  matter `name`, `description`, per the Agent Skills standard).
- Upload with `POST /v1/skills` (multipart `files[]` or a zip with one
  top-level folder). New versions go to `/v1/skills/{id}/versions`; a
  version GET may 404 briefly after upload. `default_version` /
  `latest_version`.
- Limits: zip <= 50 MB, <= 500 files per version, uncompressed file
  <= 25 MB, exactly one `SKILL.md`.
- Hosted shell: `environment.skills: [{type: skill_reference, skill_id,
  version?} | {type: inline, name, description, source {type: base64,
  media_type: application/zip, data}}]`. Local shell: `environment {type:
  local, skills: [{name, description, path}]}` (no skill references).
- Skill metadata enters the user-priority context, not the system prompt.
- Managed via `client.skills` (CRUD + versions + content); curated
  first-party skills exist (e.g. openai-spreadsheets).

### 7.14 Async tool calling
- `async: true` on a function or custom tool (GPT-6 Astra and later); call
  items echo `async: true` (Python attribute `async_`).
- The app runs the tool on its own schedule and returns the output later
  with the original `call_id` (`function_call_output` /
  `custom_tool_call_output`), via `previous_response_id` or replay.
- Not for hosted built-in tools or programmatic calling; in multi-agent
  runs, do not combine with parallel tool calls.
- Wait-for-result and ask-the-user patterns are app-defined functions, not
  built-ins.

---

## 8. Structured outputs

- `text.format = {type: json_schema, name, schema, strict: true}`
  constrains output server-side; `client.responses.parse(text_format=
  PydanticModel)` wraps it and returns `ParsedResponse.output_parsed`.
- The first request with a new schema pays extra latency for schema
  processing.
- Refusals arrive as a `refusal` content part. Check
  `incomplete_details.reason` (`max_output_tokens`, `content_filter`)
  before parsing.
- Schema rules:
  - The root must be an object and not `anyOf`; every field is required
    (optional via a null union); `additionalProperties: false` on every
    object.
  - Supported: string (`pattern`, `format`: date-time, time, date,
    duration, email, hostname, ipv4, ipv6, uuid), number/integer
    (`multipleOf`, `minimum`, `maximum`, `exclusiveMinimum`,
    `exclusiveMaximum`), boolean, object, array (`minItems`, `maxItems`),
    enum, `anyOf`, `$defs`, recursion (`#` or explicit `$ref`).
  - Unsupported: `allOf`, `not`, `dependentRequired`, `dependentSchemas`,
    `if`/`then`/`else`. Fine-tuned models also lack the string, number,
    `patternProperties` and array keywords.
  - Output keys follow schema order.
- Limits:
  - 5,000 object properties total and 10 levels of nesting.
  - 120,000 characters across property names, definition names, enum
    values and const values.
  - 1,000 enum values total; a string enum with more than 250 values has at
    most 15,000 characters.
- JSON mode (`{type: json_object}`) guarantees valid JSON only, and the
  context must contain the string "JSON" or the request errors.
- Mid-conversation format changes go through `configuration_update`
  (section 3); parse those answers with `parse_as`.
- The SDK also carries shared `{type: grammar, grammar}` and `{type:
  python}` response formats (custom grammar guide).
- Chat Completions mirrors with `response_format` and `chat.completions.parse`
  (`LengthFinishReasonError` / `ContentFilterFinishReasonError` on bad
  finish reasons).

---

## 9. Prompt caching economics observed (live)

Measured at gpt-5.1 rates (1.25 input, 0.125 cached).

| Scenario | Input | Cached | Call cost |
|---|---|---|---|
| Turn 1, cold prefix | 5,996 | 0 | $0.0076 |
| Turn 2, same session | 6,016 | 5,888 | $0.0010 |
| Tool loop call 2 | 6,057 | 5,888 | $0.0012 |
| Cross-process, warm prefix | 6,020 | 3,840 | $0.0036 |
| 4-call MCP turn total | 26,520 | 24,576 | $0.0074 |

The whole live probing campaign (streaming, tools, images, containers, MCP,
all three state patterns) cost about $0.15. A turn's tool loop re-sends the
full prefix per call; with caching this costs ~10% of face value from the
second call onward.

---

## 10. The rest of the platform (inventory)

- **Images API** (`client.images`):
  - `generate`: prompt <= 32,000 chars, explicit model, n 1..10, quality,
    size (the section 7.4 rules), background, moderation,
    output_format/compression, partial_images + `stream=True`, `complexity`,
    GIF `frame_count` / `frame_duration_ms`, `svg {model, reasoning}`. SVG
    needs n=1 and no streaming, partials or compression; edits cannot
    produce SVG.
  - `edit`: up to 16 png/webp/jpg inputs under 50 MB each, `mask` (PNG
    < 4 MB), `markup` (GPT Image 2.5 and 2.6: a transparent PNG overlay at
    the first image's size, not with mask), input_fidelity.
  - GPT image models always return base64; `response_format`, `style` and
    `user` are legacy (use `safety_identifier`).
  - Differs from the tool: direct call, `ImagesResponse`, no model-decided
    invocation.
- **Vision inputs**:
  - Limits: PNG, JPEG, WEBP or non-animated GIF; payload <= 512 MB;
    <= 1,500 images per request; <= 30,000 patches per image (rejected, not
    resized).
  - Image tokens: 32px patches times a model multiplier (1.2 on gpt-6-astra,
    gpt-5.6, gpt-5.5, gpt-5.4, gpt-5.2).
  - `high` is 2,500 patches; `original` keeps dimensions (up to 65,535 px on
    gpt-6-astra and gpt-5.6; 10,000 patches / 6,000 px on gpt-5.5 and
    gpt-5.4). `low` is 512x512 on gpt-6-astra and gpt-5.6, but 2,048 px /
    6,144 patches on gpt-5.4, where it can cost more than `high`.
  - gpt-5.2 and gpt-4.1-mini have no `original`; gpt-5.1, gpt-4.1 and gpt-4o
    are tile-based.
- **Audio**:
  - Transcription: gpt-transcribe for files (0.0045/min, streams completed
    files, reports detected languages) and gpt-live-transcribe for live
    audio (0.017/min); both take `prompt`, `keywords` and `languages`.
    whisper-1, the gpt-4o-transcribe family and `/v1/audio/translations` go
    on 2027-02-26 (translation moves to `v1/realtime/translations`).
  - Speech: `audio.speech` (tts-1, tts-1-hd, gpt-4o-mini-tts) goes on
    2027-01-06, in favor of gpt-realtime-2.1-mini over the Realtime API. 13
    voices (alloy, ash, ballad, coral, echo, fable, nova, onyx, sage,
    shimmer, verse, marin, cedar); formats mp3, opus, aac, flac, wav, pcm.
- **GPT-Live** (`v1/live/sessions`, GA 2026-09-10): gpt-live-1 full-duplex
  voice.
  - The backend model runs through Responses delegation (OpenAI runs it) or
    client delegation.
  - Transports: WebRTC (recommended), WebSockets, SIP (outbound since
    2026-11-02), with a sideband server connection.
  - $0.05/min billed per second; backend usage is billed separately.
- **Realtime**: `client.realtime.connect()` WebSocket with auto-reconnect,
  `client_secrets` for browser auth, SIP call control
  (accept/reject/refer/hangup), models gpt-realtime-2.1 and -mini (128k
  context, 32k out); the legacy audio and realtime models shut down
  2027-01-20.
- **Decisions** (`client.decisions.create`, `POST /v1/decisions`, GA
  2026-10-22, gpt-6-luna only):
  - Request: `{model, input, questions[1..400]}`. Input is a string or
    messages with function/custom tool calls, `input_json` parts, and
    images by data URL or public URL (no file_id).
  - Question types: `predicate` (probability), `choice` (choices, then
    choice + probabilities + confidence), `score` (2..10 ordered levels,
    then a probability-weighted score); plus a `refusal` answer type.
  - Caching: an implicit breakpoint at the end of the shared input; the
    questions stay outside the prefix.
  - Billing: uncached input 0.10/1M, cached input at gpt-6-luna's standard
    cache rates, output not charged. About 10x faster than Responses. Usage via `GET
    /v1/organization/usage/decisions` (admin key). ZDR and HIPAA eligible.
- **Agents API** (public beta 2026-09-10):
  - `POST /v1/agents/sessions` with `OpenAI-Beta: agents=v1`
    (`client.beta.agents.sessions`).
  - Concepts: an agent (model, instructions, tools, MCP, multi_agent); an
    environment (OpenAI-hosted, self-hosted with `workspace_directory` and
    `capability_directories` <= 32, or none); durable sessions; events.
  - Runs the managed Codex harness: commands, skills, MCP, steering,
    compaction, subagents, resume; programmatic tool calling is on by
    default. Ultrafast and computer use are available.
  - Billing: model + tool + container rates. US data residency only; no ZDR.
- **Embeddings, Files, Uploads (multipart), Batches, Models**: classic
  services; files feed vision/vector stores. (live 2026-09-30)
  `models.retrieve` answers 404 for an id the key cannot use, image model
  ids included, so it validates an id before a request spends anything on
  it.
- **Moderations** (`omni-moderation-latest`):
  - Free; text and images (files <= 20 MB), no audio.
  - 13 categories: text-only harassment(/threatening), hate(/threatening),
    illicit(/violent), sexual/minors; text and image self-harm(/intent,
    /instructions), sexual, violence(/graphic). Image-only input scores 0 on
    the text-only categories.
  - Inline on Responses and Chat Completions via `moderation: {model}`: the
    model still generates; results land at `response.moderation.input` /
    `.output`. Tool arguments and outputs are covered; tool names, schemas
    and response formats are not.
- **Fine-tuning**: winding down; closed to new users, new jobs end
  2027-01-06 for active customers, fine-tuned models serve until their base
  models are deprecated. Jobs (+pause/resume, checkpoints, permissions),
  alpha graders (supervised/DPO/reinforcement).
- **Videos (Sora)**: the API and sora-2 / sora-2-pro shut down 2026-09-24;
  the SDK still carries `client.videos`.
- **Evals**: read-only since 2026-10-31, shut down 2026-11-30 together with
  Agent Builder (ChatKit stays).
- **Webhooks**:
  - Standard Webhooks; headers `webhook-id`, `webhook-timestamp`,
    `webhook-signature` (`v1,<base64>`, space-separated, any match counts).
    HMAC-SHA256 over `id.timestamp.body` with a base64-decoded `whsec_`
    secret.
  - `client.webhooks.unwrap/verify_signature`: tolerance 300 s, rejecting
    stale and future timestamps; raises `InvalidWebhookSignatureError`, a
    ValueError.
  - Delivery: answer 2xx within seconds; retries with exponential backoff
    for up to 72 hours; 3xx counts as failure; duplicates are possible, so
    dedupe on `webhook-id`.
  - Endpoint management: `client.webhooks.create/retrieve/update/list/
    delete/rotate_secret(keep_old_secret_active_for_24_hours)/test`
    (`/webhook_endpoints`), plus `webhooks.event_types`.
  - Events: batch, response, eval run, fine-tuning job,
    `realtime.call.incoming`, video, `agent.environment.*`,
    `agent.session.*`, `safety.alert.created`.
- **Admin** (`client.admin`, admin key via `admin_api_key` /
  `OPENAI_ADMIN_KEY`): audit logs, org usage/costs by service, invites,
  users, groups, roles, projects with API keys, rate limits, model and
  hosted-tool permissions, certificates, data retention, spend alerts.
- **Chat Completions**: unchanged shape; stored by default for new accounts;
  web search via `web_search_options` + gpt-5-search-api (200k context);
  cached tokens under `usage.prompt_tokens_details.cached_tokens` (different
  spelling than Responses).
- **Libraries**: official SDKs for Python, JS/TS, .NET, Java (beta), Go
  (beta, `openai-go/v3`) and Ruby; a generated OpenAI CLI (`brew install
  openai/tools/openai`); Agents SDKs for Python and TS.

---

## 11. Python SDK mechanics (openai 3.46.0)

- **The transport is HTTPX2.**
  - Requirements: `httpx2>=2.12.0,<3`, `anyio`, `jiter`, `pydantic`,
    `sniffio`, `typing-extensions`. Legacy `httpx` is not a dependency, and
    neither is `certifi`.
  - Extras: `aiohttp`, `bedrock`, `vertex`, `realtime` (websockets), `datalib`,
    `voice-helpers`.
  - Custom clients, transports, timeouts, URLs and limits take their
    `httpx2` equivalents. `DefaultHttpx2Client` / `DefaultAsyncHttpx2Client`
    keep the SDK's own pool (1,000 connections, 100 keepalive) and follow
    redirects; the `DefaultHttpxClient` names resolve to HTTPX2 clients.
  - A legacy `httpx` client is accepted at runtime when `httpx` is already
    imported, at the cost of static type checking.
- **The exception trees are disjoint**: `httpx.HTTPError` and
  `httpx2.HTTPError` share no ancestry, so a handler written against one
  silently stops catching under the other.
  - In-band SSE `error` payloads raise `APIError`.
  - In 3.24 and later, a transport failure *during iteration* is wrapped:
    `Stream._iter_events` turns a timeout into `APITimeoutError` and an
    `httpx2.RequestError`, `ssl.SSLError` or `anyio.EndOfStream` into
    `APIConnectionError`. Earlier 3.x releases surface the raw `httpx2`
    error.
  - Code that supports releases on both sides of 3.24 catches both
    `httpx2.HTTPError` and `APIError` around stream consumption.
  - The SSE decoder has no line or event size limit. Async streams drain an
    HTTP/1.1 body after `[DONE]`.
- **TLS trust is the operating system's**: with `verify=True`, HTTPX2
  (2.13.1, `_config.create_ssl_context`) loads `SSL_CERT_FILE` or
  `SSL_CERT_DIR` when `trust_env` is on, and otherwise verifies against the
  OS trust store through `truststore`; the SDK does not install `certifi`.
  Minimal containers, TLS-inspecting corporate proxies and custom bundles
  need one of those variables, or an explicit `ssl.SSLContext` passed as
  `verify`.
- Client: `OpenAI(...)`.
  - Credentials: `api_key` (string, or a callable refreshed per request),
    `admin_api_key`, `workload_identity`. With none of them set, it raises
    `OpenAIError` at construction.
  - Routing: `organization`, `project`, `webhook_secret`, `provider`,
    `base_url`, `data_residency`, `websocket_base_url`.
  - Transport: `timeout=600s (connect 5s)`, `max_retries=2`,
    `default_headers`, `default_query`, `http_client`.
  - Env: OPENAI_API_KEY, OPENAI_ADMIN_KEY, OPENAI_ORG_ID, OPENAI_PROJECT_ID,
    OPENAI_BASE_URL, OPENAI_WEBHOOK_SECRET, OPENAI_CUSTOM_HEADERS
    (newline-separated `Name: value`).
  - OPENAI_LOG takes debug, info, warning, error or critical. It configures
    the `openai` logger only, leaves transport loggers to the application,
    and redacts `api-key`, `authorization` and `x-amz-security-token`.
- `data_residency`: `global`, `us`, `eu`, `ae`, `au`, `in`, `jp`, mapping to
  `https://<region>.api.openai.com/v1`. It is exclusive with `base_url`,
  `websocket_base_url` and `provider`.
- Auth alternatives:
  - `workload_identity` with a subject token: k8s service account, Azure
    managed identity, GCP id token, or a custom provider. A 401 invalidates
    the token and replays the request once.
  - An X.509 workload identity: mTLS base URL, not usable on WebSockets.
  - `provider=bedrock(...)` or `provider=vertex(...)`: OpenAI-owned
    factories that configure auth and URL and conflict with `api_key`,
    `admin_api_key`, `workload_identity` and `base_url`.
  - Async mirror `AsyncOpenAI`; the `aiohttp` extra supplies an
    HTTPX2-native transport (`DefaultAioHttpClient`).
- Resources: `responses`, `chat`, `completions`, `conversations`,
  `decisions`, `embeddings`, `files`, `uploads`, `images`, `audio`,
  `moderations`, `models`, `batches`, `vector_stores`, `containers`,
  `skills`, `fine_tuning`, `evals`, `webhooks`, `realtime`, `live`,
  `safety`, `content_provenance_checks`, `admin`, `videos`, `beta`.
- Retries (`_base_client.py`, `_constants.py`):
  - What retries: 408, 409, 429, 5xx, timeouts and connection errors, 2
    retries by default; `x-should-retry: true|false` overrides the status
    rule.
  - Server delay: `retry-after-ms`, then `retry-after` (seconds or an HTTP
    date), honored up to 120 s. A longer one means no retry at all; the
    error-codes guide warns that the library "can stop automatic retries".
  - Otherwise the wait is 0.5 s doubling per retry, capped at 8 s, less a
    random 0 to 25%.
  - A retry happens only when the request body can be replayed (bytes, a
    list/tuple, or a seekable stream).
  - A non-GET request gets an idempotency key reused across its retries,
    but the OpenAI client names no header to send it in, so a retried POST
    goes out without one. Each attempt carries `x-stainless-retry-count`.
- Errors:
  - `APIStatusError` subtypes: BadRequest 400, Authentication 401
    (+OAuthError), PermissionDenied 403, NotFound 404, Conflict 409,
    UnprocessableEntity 422, RateLimit 429, InternalServerError >= 500.
  - `APIConnectionError` / `APITimeoutError`.
  - `.code`, `.param` and `.type` come from the error body, `.request_id`
    from x-request-id, and the message text includes the body's
    `error.message`.
  - Also: `SubjectTokenProviderError`, `WebSocketConnectionClosedError`
    (`unsent_frames`, `unsent_messages`), `WebSocketQueueFullError`,
    `InvalidWebhookSignatureError`.
- Conveniences: `response.output_text`, `_request_id` on every object,
  `with_options(timeout=, max_retries=)`, `.with_raw_response` /
  `.with_streaming_response`, auto-paginating list iterators,
  `extra_query/extra_body/extra_headers` escape hatches, undocumented
  endpoints via `client.get/post`.
- Sharp edge (live): pydantic `model_dump()` on fresh output items warns
  when the server sends union variants newer than the SDK literals (e.g.
  web-search source `type: "api"`); serialize with `warnings=False`.
- Sharp edge (live 2026-09-30): the SDK models a wire field named `async` as
  `async_`, and a plain `model_dump()` keeps the Python name; resending that
  item is a 400 ("Did you mean 'async'?"). Dump with `by_alias=True` to get
  the wire's own names back.

---

## 12. Agents SDK (openai-agents 0.24.0), for context

Requirements and backends:

- `openai>=3.0.0,<4`, `httpx2>=2.12.0`, `mcp>=1.19.0,<3`,
  `websockets>=15,<17`; Python 3.10+.
- Drives the Responses API (HTTP, or the Responses WebSocket via
  `OpenAIResponsesWSModel`), with Chat Completions and 100+ other providers
  through the any-llm and litellm extras.
- Four run modes: `Agent`, `SandboxAgent`, `RealtimeAgent`
  (gpt-realtime-2.1) and `VoicePipeline`.

Agent and runner:

- `Agent` fields: instructions (static, or a callable taking ctx and
  agent), tools, handoffs, output_type, input/output guardrails, hooks,
  mcp_servers + mcp_config, prompt templates, tool_use_behavior,
  reset_tool_choice.
- `Runner.run/run_sync/run_streamed` take session, previous_response_id,
  auto_previous_response_id, conversation_id, max_turns (default 10;
  `None` disables), error_handlers, and RunState for serializable
  human-in-the-loop pause/resume.
- `RunConfig` adds:
  - `sandbox`;
  - `tool_execution` (`max_function_tool_concurrency`,
    `pre_approval_tool_input_guardrails`);
  - `tool_not_found_behavior`, `tool_name_collision_policy`,
    `tool_error_formatter`;
  - `reasoning_item_id_policy`, `nest_handoff_history` (beta).

Tools:

- `@function_tool`: schema from signature + docstring, async-only timeouts,
  needs_approval, tool-level guardrails, defer_loading, allowed_callers,
  `output_type` / `output_json_schema`, which go on the wire as
  `output_schema`.
- The default failure message is now fixed text that does not expose the
  exception.
- Hosted wrappers: WebSearchTool (image results included), FileSearchTool,
  CodeInterpreterTool, ImageGenerationTool, ComputerTool, HostedMCPTool,
  ShellTool (local executor or hosted containers + skills), ApplyPatchTool,
  CustomTool, ToolSearchTool, ProgrammaticToolCallingTool, and the older
  LocalShellTool. `tool_namespace()`, agents-as-tools and `codex_tool`.

Other components:

- Handoffs with input filters.
- Sessions: SQLite, advanced and async SQLite, OpenAI Conversations, a
  Responses compaction wrapper, SQLAlchemy, Redis, encrypted, Dapr,
  MongoDB.
- Guardrails with tripwires.
- `ModelSettings`: `prompt_cache_retention`, `prompt_cache_options`,
  `context_management`, opt-in runner-managed `retry`, a per-attempt
  `timeout`, `preserve_raw_usage`.
- Auto-injected `prompt_cache_key`:
  `agents-sdk:<kind>:<sha256[:32]>`, grouped by conversation, session or
  group id, else one key per run. Official OpenAI clients only; skipped
  when extra_args or extra_body carry one.
- Tracing to the OpenAI dashboard; disable with
  OPENAI_AGENTS_DISABLE_TRACING=true|1. Sensitive data is included unless
  OPENAI_AGENTS_TRACE_INCLUDE_SENSITIVE_DATA is false.
- MCP stdio/SSE/streamable-HTTP clients with tool filtering.
- Sandbox agents: manifests, snapshots, UnixLocal and Docker clients,
  hosted clients (Blaxel, Cloudflare, Daytona, E2B, Modal, Runloop, Vercel).
- Temporal integration.

Default model `gpt-5.6-luna` (env OPENAI_DEFAULT_MODEL), with effort `none`
and verbosity `low`; names outside `gpt-5*` get empty default settings.
`agents.testing` drives workflows deterministically with no provider
request; the realtime and voice testing modules are gone.

Pieces worth reading as reference implementations of what minx builds by
hand:

- `allowed_callers` on FunctionTool, CustomTool, ShellTool, ApplyPatchTool,
  HostedMCPTool and CodeInterpreterTool, with `ProgrammaticToolCallingTool()`
  as the hosted marker; `run_internal/tool_caller.py` raises
  `ModelBehaviorError` when a call's caller is not allowed, or a program
  call names no live parent program. It is the first-class form of
  `toolkit._program_callable` and `executors._with_caller`, so it is what to
  check minx's caller round-trip against.
- The Responses adapter raises `ModelBehaviorError` on a non-streaming
  response whose status is `failed` or `incomplete`, and on a streamed
  `response.failed` / `response.incomplete` / `error` terminal event. It
  counts a completed request that carries no usage block as one request,
  which is what `SessionUsage.add` does when it counts the call and marks
  the session cost partial.
- `Agent.reset_tool_choice` defaults to true, so a forced `tool_choice`
  binds one tool round and the next call goes without it ("This ensures
  that the agent doesn't enter an infinite loop of tool usage"). minx drops
  `tool_choice: required` after a tool round for the same reason.

---

## 13. Empirical findings (live)

1. `shell` + `code_interpreter` in one request: 400
   `mutually_exclusive_parameters`. Neither the shell nor the code
   interpreter guide mentions it (2026-11-08).
2. gpt-5.1 runs web_search and image_generation; the guides omitted it at
   the time, and the gpt-5.1 model page now lists both.
3. On gpt-5.1, prefix cache hits cross processes and cache keys; there the
   key is routing affinity, nothing more.
4. web_search on gpt-5.1 at effort `none` silently produces reasoning
   tokens (36..42 observed per search).
5. One `partial_image` event arrives even when `partial_images` is unset;
   partial index 0 equals the final frame.
6. Conversations-mode history showed no cache discount in a short probe,
   unlike previous_response_id chains; budget accordingly.
7. SDK type unions lag the server; `model_dump(warnings=False)` or noisy
   stderr.
8. `httpx` and `httpx2` errors are unrelated in both directions (`issubclass`
   false each way), and `APIStatusError` accepts a response object from
   either library at runtime. A test built on the legacy type therefore
   passes against a handler that catches nothing.
9. (2026-09-30) With `reasoning` omitted, `temperature` is a 400 on the
   gpt-6 family, and accepted on gpt-5.1 and gpt-5.4.
10. (2026-09-30) `max_output_tokens` 1 and 15 are rejected as below the
    minimum; 16 is accepted.
11. (2026-09-30) `service_tier: scale` is rejected on every model probed,
    gpt-5.1 through gpt-6.
12. (2026-09-30) Resending an output item dumped without `by_alias` carries
    `async_` and is a 400 that names `async`.
13. (2026-09-30) A negative `exit_code` in a `shell_call_output` is accepted.
14. (2026-09-30) `models.retrieve` answers 404 for an unknown model id,
    image model ids included.
