# The OpenAI API, in full (verified 2026-08-31, GPT-6 2026-09-22, probes 2026-09-30)

Complete capability reference for the OpenAI platform. Sources:
developers.openai.com docs and API reference (platform.openai.com 301s
there), the `openai` 3.16.2 Python SDK source (OpenAPI-generated, read from
the installed wheel), the `openai-agents` 0.22.0 repo at HEAD, and live probing
of the production API. Facts observed live are tagged **(live)** and date from
the 2026-07-31 probe run, or carry their own date. What minx wires:
[docu_codebase.md](docu_codebase.md) section 11.

---

## 1. Platform map

| API | Transport | Purpose |
|---|---|---|
| **Responses** `/v1/responses` | HTTP + SSE, WebSocket | The primary API: text, reasoning, all tools, state |
| Chat Completions `/v1/chat/completions` | HTTP + SSE | Legacy surface; still maintained |
| Conversations `/v1/conversations` | HTTP | Durable server-side threads for Responses |
| Realtime | WebSocket, SIP | Speech-to-speech (`gpt-realtime-2.1`), call control |
| Images `/v1/images` | HTTP | Direct generation/edit outside the tool loop |
| Audio | HTTP | TTS, transcription (incl. diarization), translation |
| Embeddings, Files, Uploads, Batches, Fine-tuning, Moderations, Models | HTTP | Classic platform services |
| Vector stores, Containers, Skills, Evals, Videos (Sora), Webhooks, Admin | HTTP | Tool backends, evaluation, media, org management |

OpenAI's own decision rule: call the **Responses API directly** when one
model call plus tools and application-owned logic is enough; adopt the
**Agents SDK** when the framework should own orchestration (handoffs,
sessions, guardrails, tracing). A chat CLI is the first case.

---

## 2. Models (September 2026)

Prices in USD per 1M tokens: input / cached input / output.

| Model | Context | Max out | Price | reasoning_effort | Cutoff |
|---|---|---|---|---|---|
| gpt-6-astra (flagship) | 1,050,000 | 128,000 | 10.00 / 1.00 / 50.00 | low..max; no none | 2026-04-30 |
| gpt-6-sol | 1,050,000 | 128,000 | 2.00 / 0.20 / 10.00 | medium default; none..max | 2026-04-20 |
| gpt-6-luna | 1,050,000 | 128,000 | 0.10 / 0.01 / 0.50 | medium default; none..max | 2026-05-18 |
| gpt-5.6-sol | 1,050,000 | 128,000 | 4.00 / 0.40 / 20.00 | none..max | 2026-02-16 |
| gpt-5.6-terra | 1,050,000 | 128,000 | 2.00 / 0.20 / 12.00 | none..max | 2026-02-16 |
| gpt-5.6-luna | 1,050,000 | 128,000 | 0.20 / 0.02 / 1.20 | none..max | 2026-02-16 |
| gpt-5.5 | 1,050,000 | 128,000 | 5.00 / 0.50 / 30.00 | medium default; none..xhigh | 2025-12-01 |
| gpt-5.5-pro | 1,050,000 | 128,000 | 30.00 / n/a / 180.00 | high default; medium..xhigh | 2025-12-01 |
| gpt-5.4 | 1,050,000 | 128,000 | 2.50 / 0.25 / 15.00 | none default; +xhigh; tool_search | 2025-08-31 |
| gpt-5.4-mini | 400,000 | 128,000 | 0.75 / 0.075 / 4.50 | | |
| gpt-5.4-nano | 400,000 | 128,000 | 0.20 / 0.02 / 1.25 | | |
| gpt-5.4-pro | 1,050,000 | 128,000 | 30.00 / n/a / 180.00 | | |
| gpt-5.2 | 400,000 | 128,000 | 1.75 / 0.175 / 14.00 | none default; +xhigh; previous frontier | 2025-08-31 |
| gpt-5.2-pro | 400,000 | | 21.00 / n/a / 168.00 | | |
| gpt-5.1 | 400,000 | 128,000 | 1.25 / 0.125 / 10.00 | **none default**; low/medium/high; no minimal/xhigh | 2024-09-30 |
| gpt-5-pro | | | | high only; Responses-only | |

The gpt-6 and gpt-5.6 families carry a fourth rate: cache writes at 1.25x
uncached input (gpt-6 astra 12.50, sol 2.50, luna 0.125; gpt-5.6 sol 5.00,
terra 2.50, luna 0.25 per 1M). Prompts over 272K input tokens bill 2x input
and cache rates and 1.5x output for the whole request on gpt-6, gpt-5.6,
gpt-5.5, gpt-5.4 and their pro variants. gpt-5.6-sol's rates are promotional at
least through 2026-11-21. Regional processing (a prefixed domain with a
Global-geography project key) adds a 10% uplift on models released from
2026-03-05. The gpt-6 models take 922,000 input tokens at most, and there is
no gpt-6 terra. Astra shipped 2026-09-03, sol and luna 2026-09-22. gpt-5.2-pro
is served and streams on the Responses API (live 2026-09-30).

Also current: gpt-5.3-codex (2026-02-24), gpt-5.6-cyber behind the Daybreak
Blue and Red access tiers for approved security defenders (2026-08-07), the
gpt-5/gpt-4.1/gpt-4o legacy families, o-series (o3, o3-pro, o4-mini),
`gpt-5-search-api` (Chat Completions web search, 200k context). Image models:
gpt-image-2 (2026-04-21), gpt-image-1.5, gpt-image-1, gpt-image-1-mini,
chatgpt-image-latest. Realtime: gpt-realtime-2.1 and gpt-realtime-2.1-mini.
Video: sora-2, sora-2-pro. Flagged unverified: gpt-5.1-mini
(in the API enum, no model page), gpt-5.1-nano (no first-party trace).

Parameter compatibility rules:

- gpt-5.1 and later: `temperature`, `top_p`, `logprobs` are honored **only
  when reasoning effort is none**; `minimal` effort is gpt-5-era only. With
  `reasoning` omitted altogether, `temperature` is a 400 on the gpt-6 family
  and accepted on gpt-5.1 and gpt-5.4, so only an explicit effort `none` is
  safe everywhere (live 2026-09-30).
- gpt-5.6 extends the effort scale with `max`, and defaults
  `reasoning.context` to `all_turns` (earlier models default to
  `current_turn`), so prior turns' reasoning renders into each new sample
  wherever the request carries history. The response echoes the effective
  value.
- gpt-6 keeps `max`. gpt-6-astra rejects `none` (400 `unsupported_value`),
  sol and luna take `none` through `max`, and none of them take `minimal`
  (live 2026-09-22). On gpt-6-sol and gpt-6-luna, Chat Completions allows
  function calling only at effort `none`; the Responses API has no such limit.
- `minimal` also refuses `web_search` and `image_generation` in the same
  request: the 400 names the tools before it reaches the effort value (live
  2026-09-22).
- `detail` on an `input_image` part takes `low`, `high`, `auto` or `original`
  (gpt-5.4 and later). On gpt-5.5 and gpt-5.6, `auto` and an omitted `detail`
  both behave as `original`; on gpt-5.4 they behave as `high`.
- o-series: omit `temperature`, `top_p`, penalties, `logit_bias`,
  `max_tokens` entirely (use `max_output_tokens`); no parallel tool calls.
- Models before gpt-5.1 default to `medium` effort and reject `none`.
- Gone: the Assistants API (2026-08-26), `gpt-5.2-chat-latest` and
  `gpt-5.3-chat-latest` (2026-08-10), `gpt-5.1-chat-latest`, the gpt-5.1-codex
  family, `gpt-5.2-codex`, `computer-use-preview`, `gpt-4o-search-preview` and
  the deep-research variants (2026-07-23), dall-e-2/3 (2026-05-12).
- Shutting down: Videos and Sora 2 on 2026-09-24, legacy GPT snapshots and
  `o4-mini-2025-04-16` on 2026-10-23, reusable prompt objects, the Evals
  platform and Agent Builder on 2026-11-30, the gpt-image-1 family on
  2026-12-01, the gpt-5 and o3 snapshots on 2026-12-11, new fine-tuning jobs
  on 2027-01-06, the legacy audio and realtime models on 2027-01-20.

---

## 3. Responses API: request surface

`client.responses.create(**params)`. Every parameter, current semantics:

| Param | Semantics |
|---|---|
| `model` | Any model id; Responses-only ids exist (pro models, codex variants, deep research, computer-use-preview) |
| `input` | String (shorthand for one user message) or item array: messages with `input_text` / `input_image` / `input_file` parts, tool output items, `item_reference {id}`, echoed output items |
| `instructions` | System/developer message, string **or item list**. NOT inherited across `previous_response_id` chains; resend every call |
| `previous_response_id` | Server replays the full prior thread (reasoning included). Mutually exclusive with `conversation` |
| `conversation` | Conversation id or `{id}`; server prepends stored items and appends this turn's items after completion |
| `store` | Default true, 30-day retention; false for stateless/ZDR flows |
| `stream`, `stream_options` | SSE semantic events; `{include_obfuscation}` |
| `background` | Async execution; poll/`cancel()`/re-stream via `retrieve(stream=True, starting_after=n)` |
| `reasoning` | `{effort: none..max (max from gpt-5.6), summary: auto\|concise\|detailed, context: auto\|current_turn\|all_turns}` (`generate_summary` deprecated) |
| `text` | `{verbosity: low\|medium\|high, format: {type: text} \| {type: json_schema, name, schema, strict, description} \| {type: json_object}}` |
| `max_output_tokens` | Min 16, includes reasoning tokens. (live 2026-09-30) 15 is rejected as below the minimum, 16 accepted |
| `max_tool_calls` | Cap across built-in tool calls in one response |
| `include` | `file_search_call.results`, `web_search_call.results`, `web_search_call.action.sources`, `message.input_image.image_url`, `computer_call_output.output.image_url`, `code_interpreter_call.outputs`, `reasoning.encrypted_content`, `message.output_text.logprobs` |
| `parallel_tool_calls` | Default true; unsupported at gpt-5 `minimal` effort and on o-series; never with custom tools |
| `tool_choice` | `auto` / `none` / `required` / forced `{type: function\|custom\|mcp\|image_generation\|..., name?}` / `{type: allowed_tools, mode: auto\|required, tools: [...]}` |
| `tools` | Section 7 |
| `prompt` | Stored prompt template `{id, version, variables}`. Reusable prompt objects are **deprecated** (announced 2026-06-03, alongside the Evals platform and Agent Builder) |
| `prompt_cache_key` | Cache routing hint, replaces `user` (section 5) |
| `prompt_cache_retention` | `in_memory` or `24h`; deprecated on gpt-5.6+ (section 5) |
| `prompt_cache_options` | gpt-5.6+: `{mode: implicit\|explicit, ttl: 30m}` (section 5) |
| `safety_identifier` | Hashed end-user id, max 64 chars (abuse attribution) |
| `service_tier` | `auto` / `default` / `flex` / `scale` / `priority` / `fast` / `ultrafast`. `fast` and `priority` both select Fast mode, and gpt-5.6 and earlier report `priority` back either way. Fast mode carries prompts over 272K tokens on the gpt-5.6 family. Scale Tier is separate purchased quota, billed apart from Fast mode; the Responses API rejects `scale` on every model probed, gpt-5.1 through gpt-6, listing `auto`, `default`, `fast`, `flex` and `priority` as supported (live 2026-09-22 and 2026-09-30), and points gpt-5.6 and later at Reserved Tier instead. `ultrafast` is access-controlled, currently gpt-5.6-sol only, and a response served through it reports `service_tier=ultrafast` |
| `multi_agent` | Beta: `{enabled, max_concurrent_subagents (default 3)}`, a root agent spawning subagents in parallel. Needs `responses_multi_agent=v1` in the SDK `betas` argument or the `OpenAI-Beta` header. Typed under `client.beta.responses`, whose create params add exactly `multi_agent` and `betas` over the stable surface. Adds `multi_agent_call`, `multi_agent_call_output` and `agent_message` items, driven by hosted actions (`spawn_agent`, `send_message`, `followup_task`, `wait_agent`, `interrupt_agent`, `list_agents`) the client must NOT answer. gpt-5.6 only; works with `store: false` |
| `metadata` | 16 pairs, key <= 64 chars, value <= 512 chars |
| `temperature`, `top_p`, `top_logprobs` | Model-conditional (section 2) |
| `context_management` | `[{type: compaction, compact_threshold >= 1000}]`, server-side auto-compaction |
| `moderation` | `{model}`, e.g. omni-moderation-latest, applied to input and output; the response carries the scores for both |
| `truncation` | **Deprecated** (`auto` / `disabled`) |
| `user` | **Deprecated**, split into `safety_identifier` + `prompt_cache_key` |

Resource methods beyond `create`: `retrieve` (with re-streaming),
`delete`, `cancel` (background), `parse` (structured outputs into pydantic),
`stream` (helper manager), `compact` (returns user messages + one compaction
item; takes `instructions`, `prompt_cache_key`, `prompt_cache_options`,
`prompt_cache_retention`, and a `service_tier` whose SDK literal leaves out
`scale` and `ultrafast`), `input_tokens.count` (pre-flight token counting; quirk: accepts a
`personality` param that create lacks), `input_items.list` (paginated, limit
1..100 default 20), and `connect` (a persistent Responses WebSocket where you
send `response.create` events; auto-reconnect, queue cap 1,048,576).

---

## 4. Response object and conversation state

Response: `id`, `status` (`completed` / `failed` / `in_progress` /
`cancelled` / `queued` / `incomplete`), `error {code, message}`,
`incomplete_details {reason: max_output_tokens | content_filter}`, `output`
(item array), `output_text` (SDK convenience concatenation), echo of request
params, and `usage {input_tokens, input_tokens_details.cached_tokens,
input_tokens_details.cache_write_tokens, output_tokens,
output_tokens_details.reasoning_tokens, total_tokens, compute_units}`.
`compute_units` is optional on both Responses and Chat Completions usage and,
per the SDK's own field docs, always null for now, so nothing may bill or
report off it.

Output item types: `message` (content: `output_text` with `annotations` +
`logprobs`, or `refusal`), `reasoning` (summary, optional raw content,
`encrypted_content` when included), `function_call`, `custom_tool_call`,
`web_search_call`, `file_search_call`, `image_generation_call`,
`code_interpreter_call`, `shell_call`, `local_shell_call`,
`apply_patch_call`, `computer_call`, `mcp_call`, `mcp_list_tools`,
`mcp_approval_request`, `compaction`, `program`, `program_output`,
`additional_tools`, tool_search call items, and the beta multi-agent trio
(`multi_agent_call`, `multi_agent_call_output`, `agent_message`). Every
output item can be echoed back verbatim as an input item.

The three official state patterns:

1. **Chain**: send only new items + `previous_response_id`. Server replays
   history; all replayed tokens bill as input (cache-discounted). Responses
   persist 30 days.
2. **Stateless**: `store: false`, resend full history each call, echo ALL
   output items back including reasoning items
   (`include: ["reasoning.encrypted_content"]`). The ZDR-compatible pattern.
   (live) Reasoning-item passback with encrypted content works.
3. **Conversations API**: `client.conversations.create()` (seed <= 20 items,
   metadata) then `conversation=conv_...`. Items CRUD via
   `conversations.items.*`. No 30-day TTL. (live) Cross-turn recall works;
   a 2-turn probe showed 0 cached tokens on conversation-expanded history,
   unlike chain mode.

---

## 5. Prompt caching

- Automatic prefix caching on every request, no fee, no opt-in. Minimum
  1024 prompt tokens, then 128-token increments. Requests route by a hash of
  roughly the first 256 tokens.
- A cache hit needs a byte-exact prefix: instructions, tool definitions
  (identical bytes, identical order), schemas, images, history ordering.
- `prompt_cache_key` steers routing only; cache identity is the prefix
  itself. (live) Different processes with different keys but the same
  prefix hit each other's cache. Keep one prefix+key combination under
  about 15 requests/minute or it overflows to other machines.
- `prompt_cache_retention`: `in_memory` (5..10 min idle, max 1h) or `24h`
  (GPU-local offload, free, released 2025-11-13). Marked deprecated in favor
  of `prompt_cache_options.ttl`, but the two are independent and do not
  interact: retention caps how long a prefix may live, ttl floors it, so a
  gpt-5.6 request still wants both. gpt-5.5, gpt-5.5-pro and later accept only
  `24h`. On older models taking both, the default follows the org's data
  retention policy: non-ZDR orgs get `24h`, ZDR orgs `in_memory` when the
  field is unset.
- `prompt_cache_options` (gpt-5.6+): `mode` is `implicit` (one automatic
  breakpoint at the end of the latest eligible message, plus any explicit
  ones) or `explicit` (no implicit breakpoint; with no explicit breakpoint the
  request neither caches nor pays for writes); explicit ones are placed with
  `prompt_cache_breakpoint` on a content block. `ttl` is a minimum lifetime,
  defaults to `30m` and takes no other value. Four writes per request maximum;
  matching considers the latest 80 breakpoints with no content-block lookback
  limit.
- Cached input bills at 10% of the regular rate (gpt-5.1: 0.125 vs 1.25).
  Reported in `usage.input_tokens_details.cached_tokens`, available on the
  streaming `response.completed` event. Applies to server-expanded chain
  history too.
- Cache writes are free before gpt-5.6 and bill at 1.25x the uncached input
  rate from gpt-5.6 on, counted in
  `usage.input_tokens_details.cache_write_tokens` (Chat Completions:
  `prompt_tokens_details.cache_write_tokens`).
- gpt-5.6 matches exact prefixes at breakpoints only, with no fallback to
  the longest matching unmarked prefix, so a prompt whose tail moves can
  report `cached_tokens` 0 while most of its bytes are unchanged.
- A Prompt Caching dashboard (2026-08-20) reports hit rate over time, reads
  per write, and the cache-read/cache-write/uncached token split, filterable
  by model and service tier.
- Best practices: durable content first, append-only history, stable tool
  arrays (restrict per-turn with `allowed_tools` instead of mutating
  `tools`), one key per session/user.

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
- Tool progress: `response.web_search_call.in_progress` / `.searching` /
  `.completed`; `response.file_search_call.*` (same trio);
  `response.image_generation_call.in_progress` / `.generating` /
  `.partial_image` (`partial_image_b64`, `partial_image_index`) /
  `.completed`; `response.code_interpreter_call_code.delta` / `.done` plus
  `response.code_interpreter_call.in_progress` / `.interpreting` /
  `.completed`; `response.mcp_call.in_progress` / `.completed` / `.failed`;
  `response.mcp_list_tools.*`.
- Shell: five dedicated events,
  `response.shell_call_command.added` / `.delta` / `.done` (the command text as
  the model writes it, keyed by `command_index` + `output_index`) and
  `response.shell_call_output_content.delta` / `.done` (`{stdout, stderr}`
  deltas, then the final `output` list with its `outcome`). The output-content
  pair reports a hosted container's own execution; under a local `shell`
  environment the client produces the output, so only the command trio fires.
  apply_patch still has **no dedicated events** (generic item events only,
  verified absent from the union).
- Audio: `response.audio.delta` / `.done`, `response.audio.transcript.*`.

---

## 7. Tools

Declared in `tools[]`; the model decides invocation unless `tool_choice`
forces it.

### 7.1 Function calling
Flattened definition `{type: function, name, description, parameters,
strict: true, defer_loading?}`. Strict mode: `additionalProperties: false`
everywhere, every property listed in `required`, optionality via nullable
types (`["string", "null"]`). Emits `function_call {call_id, name,
arguments}` (arguments is a JSON string); reply with
`{type: function_call_output, call_id, output}` where output is a string or
content list (text/image/file parts). With chains send only the outputs +
`previous_response_id`; with manual history echo every output item
(reasoning included) before the outputs.

### 7.2 Custom tools (freeform + grammar)
`{type: custom, name, description, format: {type: text} | {type: grammar,
syntax: lark|regex, definition}}`. Input arrives as raw text in
`custom_tool_call.input`; reply with `custom_tool_call_output`. No parallel
tool calling.

### 7.3 Web search
`{type: web_search}` (dated alias web_search_2025_08_26;
`web_search_preview` is legacy: no filters/budget controls). Options:
`search_context_size` (low/medium/high, default medium; window capped at
128k regardless of model), `user_location {type: approximate, country,
city, region, timezone}`, `filters.allowed_domains/blocked_domains` (<= 100,
schemeless, subdomains included), `external_web_access: false` for
cache-only mode, `return_token_budget: default|unlimited` (GPT-5+ reasoning
only), `search_content_types: [text, image]` + `image_settings
{max_results, caption}`. The `web_search_call.action` is `search {queries,
sources}`, `open_page {url}`, or `find_in_page {pattern, url}` (the latter
two on reasoning models). Citations arrive as `url_citation {url, title,
start_index, end_index}` annotations; policy requires them visibly
clickable. `include: ["web_search_call.action.sources"]` returns every URL
consulted (third-party feeds labeled oai-sports/oai-weather/oai-finance).
Pricing: 10.00 per 1k calls plus content tokens; legacy preview 25.00/1k on
non-reasoning models; mini models bill an 8,000-token block per call.
Restrictions: unsupported at gpt-5 `minimal`; gpt-5.4 at `none` degraded per
docs. (live) Works on gpt-5.1 at default effort `none` despite the docs
model list omitting it; produces hidden reasoning tokens.

### 7.4 Image generation
`{type: image_generation}` executing gpt-image models server-side (tool
default gpt-image-1; gpt-image-2 is newest). Params: `model`, `action:
generate|edit|auto`, `size` (auto, 1024x1024, 1024x1536, 1536x1024;
gpt-image-2 takes arbitrary WxH with edges divisible by 16, max edge 3840,
aspect within 3:1, total pixels 655,360..8,294,400), `quality:
low|medium|high|auto`, `output_format: png|webp|jpeg`,
`output_compression 0..100`, `background: transparent|opaque|auto`
(transparent is in preview on gpt-image-2 and needs png or
webp, never jpeg), `input_fidelity: low|high` (not on mini;
omit for gpt-image-2, which rejects it and always runs high),
`moderation: auto|low` (blocked -> `error.code = moderation_blocked`),
`partial_images 0..3` (each partial +100 image output tokens),
`input_image_mask {file_id | image_url}` for inpainting. Result:
`image_generation_call {result: base64, revised_prompt, status}`. Multi-turn
edits: chained state or an explicit `{type: image_generation_call, id}`
input reference. Input images: `input_image` parts (data URL or file id,
purpose vision). Reference per-image output costs (1024x1024): gpt-image-2
0.006 low / 0.053 medium / 0.211 high; gpt-image-1.5 0.009/0.034/0.133;
gpt-image-1 0.011/0.042/0.167; gpt-image-1-mini 0.005/0.011/0.036.
(live) Works on gpt-5.1 despite docs list omission; one partial frame
arrives even with `partial_images` unset.

### 7.5 Shell
`{type: shell, environment: {type: local} | {type: container_auto,
file_ids?, memory_limit: 1g|4g|16g|64g, network_policy: {type: disabled} |
{type: allowlist, allowed_domains, domain_secrets}, skills?} |
{type: container_reference, container_id}}`. Local flow: model emits
`shell_call {call_id, action: {commands: [str], timeout_ms?,
max_output_length?}}` (max_output_length counts characters of combined
stdout+stderr; there is NO working_directory/env on this action); client
executes and replies `shell_call_output {call_id, output: [{stdout, stderr,
outcome: {type: exit, exit_code} | {type: timeout}}], max_output_length?}`.
Hosted containers execute server-side (both items appear in output).
Legacy `local_shell` (codex-mini only) is the variant with env/user/
working_directory. (live) Mutually exclusive with code_interpreter in one
request: 400 `mutually_exclusive_parameters`. Undocumented. (live 2026-09-30)
A negative `exit_code` in `shell_call_output` is accepted.

### 7.6 apply_patch
`{type: apply_patch}`. Emits `apply_patch_call {call_id, operation:
{type: create_file|update_file|delete_file, path, diff?}}` with V4A diffs:
`+`/`-`/space line prefixes, `@@ anchor` lines scoping a context-search
cursor, hunks located by fuzzy context match (exact, then rstrip, then
strip), `*** End of File` for tail-anchored hunks, create_file diffs are
all-`+` lines. Application is client-side; reply
`apply_patch_call_output {call_id, status: completed|failed, output?}`,
exactly one per call_id. Models: the gpt-6 and gpt-5.6 families, gpt-5.5,
5.4, 5.2, 5.1.

### 7.7 Code interpreter
`{type: code_interpreter, container: "cntr_..." | {type: auto, file_ids?,
memory_limit: 1g|4g|16g|64g (default 1g), network_policy?}}`. Server-side
Python; `code_interpreter_call {code, outputs: [{type: logs} | {type:
image, url}], container_id}` with outputs populated via
`include: ["code_interpreter_call.outputs"]`; code streams as
`response.code_interpreter_call_code.delta`. Generated files are cited as
`container_file_citation {container_id, file_id, filename}` and downloadable
via `GET /v1/containers/{id}/files/{fid}/content`
(`client.containers.files.content.retrieve`). Containers idle out after 20
minutes; eligible sessions bill per minute with a 5-minute minimum; 100 RPM
per org.

### 7.8 File search
`{type: file_search, vector_store_ids, max_num_results 1..50, filters
(comparison eq/ne/gt/gte/lt/lte/in/nin or and/or compounds over attributes),
ranking_options {ranker: auto|default-2024-11-15, score_threshold 0..1,
hybrid_search {embedding_weight, text_weight}}}`. Emits `file_search_call
{queries, status, results?}` (results via include; fields file_id, filename,
score, text, attributes). Citations: `file_citation {file_id, filename,
index}`. Backend: `client.vector_stores.create` (chunking_strategy,
`expires_after {anchor: last_active_at, days}`, metadata),
`files.upload_and_poll` and friends. Pricing 2.50 per 1k calls; storage
0.10/GB/day after 1 GB free. Store creation needs the `vector_store.write`
key scope.

### 7.9 Remote MCP
`{type: mcp, server_label, server_url | connector_id | tunnel_id,
authorization?, headers?, server_description?, allowed_tools: [names] |
{tool_names?, read_only?}, require_approval: always | never |
{always: {tool_names?, read_only?}, never: {...}}, defer_loading?}`.
First-party connectors: Dropbox, Gmail, Google Calendar, Google Drive,
Microsoft Teams, Outlook Calendar, Outlook Email, SharePoint. Output items:
`mcp_list_tools {tools: [{name, input_schema, description, annotations}]}`,
`mcp_call {name, arguments, output?, error?, approval_request_id?, status
incl. calling}`, `mcp_approval_request {id, server_label, name, arguments}`
answered by input item `mcp_approval_response {approval_request_id, approve,
reason?}`. (live) The full list -> approval -> call -> answer loop works
against a public server, heavily cache-discounted.

### 7.10 Computer use
GA `{type: computer}` tool: batched `computer_call.actions[]` (screenshot,
click, type, scroll, ...) answered with `computer_call_output` containing a
`computer_screenshot` (prefer `detail: original`); legacy
`computer_use_preview` tool (`display_width/height`, `environment:
windows|mac|linux|ubuntu|browser`) remains, but the `computer-use-preview`
model behind it shut down on 2026-07-23, so the GA tool is the only live path.
Driving it requires a real display/browser driver.

### 7.11 Tool search (deferred tools)
`{type: tool_search, execution: server|client, description?, parameters?}`
plus `defer_loading: true` on function/custom/MCP definitions and
`{type: namespace}` grouping: the model searches and loads tool definitions
on demand instead of paying for all of them upfront. gpt-5.4 and later only.

### 7.12 Programmatic tool calling
`{type: programmatic_tool_calling}`: the model writes JavaScript that OpenAI
runs in a hosted runtime, calling the request's own tools in loops, branches
and parallel, keeping intermediate results server-side instead of round-tripping
each call through the client. Eligible tools opt in with `allowed_callers`
(`["direct"]` or omitted = model-called only, `["programmatic"]` = program-only,
both = either); the SDK carries the field on function, custom, apply_patch,
shell, mcp, code_interpreter and namespace tools, and functions may declare an
`output_schema` so generated code can rely on the shape of a JSON string output.
Output items: `program {call_id, code, fingerprint}` where the fingerprint is
opaque and must be round-tripped, `program_output {call_id, result, status}`,
and ordinary `function_call` / `shell_call` / `apply_patch_call` items whose
`caller` is `{type: program, caller_id}` naming the program. The client runs
only its own calls and must echo `caller` back on the matching output, unchanged,
or the program cannot resume; it never executes the JavaScript itself. Works
under `store: false` by replaying prior output items. gpt-5.6 and later.

### 7.13 Skills
Not a standalone tool: `skills` arrays on shell environments, entries
`SkillReference {skill_id, version}` or inline bundles; managed via
`client.skills` (CRUD + versions + content). Hosted-shell feature.

---

## 8. Structured outputs

`text.format = {type: json_schema, name, schema, strict: true}` constrains
output server-side; `client.responses.parse(text_format=PydanticModel)`
wraps it and returns `ParsedResponse.output_parsed`. Grammar-constrained
text also exists as shared response formats (lark/regex, plus a python
variant). Chat Completions mirrors with `chat.completions.parse`
(`LengthFinishReasonError` / `ContentFilterFinishReasonError` on bad finish
reasons).

---

## 9. Prompt caching economics observed (live)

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

- **Images API** (`client.images`): `generate` (prompt, model, n, quality
  standard/hd/low/medium/high/auto, size incl. gpt-image-2 arbitrary sizes,
  background, moderation, output_format/compression, partial_images +
  `stream=True`), `edit` (up to 16 input files < 50 MB, mask, input_fidelity;
  docstring default gpt-image-1.5). Differs from the tool: direct call,
  `ImagesResponse`, no model-decided invocation.
- **Audio**: `audio.speech` (tts-1, tts-1-hd, gpt-4o-mini-tts snapshots),
  `audio.transcriptions` (whisper-1, the gpt-4o-transcribe family incl.
  diarization, and gpt-transcribe / gpt-live-transcribe from 2026-07-28 with
  free-form context, keyword hints and multi-language input),
  `audio.translations`.
- **Embeddings, Files, Uploads (multipart), Batches, Moderations, Models**:
  classic services; files feed vision/vector stores; moderations run
  omni-moderation-latest. (live 2026-09-30) `models.retrieve` answers 404 for
  an id the key cannot use, image model ids included, so it validates an id
  before a request spends anything on it.
- **Fine-tuning**: jobs (+pause/resume, checkpoints, permissions), alpha
  graders (supervised/DPO/reinforcement).
- **Realtime**: `client.realtime.connect()` WebSocket with auto-reconnect,
  `client_secrets` for browser auth, SIP call control
  (accept/reject/refer/hangup), models gpt-realtime-2.1 and -mini
  (2026-07-06).
- **Videos (Sora)**: create/remix/edit/extend/create_character/download,
  sora-2 and sora-2-pro; the API and both models shut down 2026-09-24.
- **Evals**: eval definitions, runs, per-item outputs, grader types. The Evals
  platform and Agent Builder are deprecated (announced 2026-06-03): evals go
  read-only 2026-10-31 and both shut down 2026-11-30.
- **Webhooks**: `client.webhooks.unwrap/verify_signature` (HMAC-SHA256 over
  `id.timestamp.body`, `whsec_` secrets, 300s tolerance; raises
  `InvalidWebhookSignatureError`, a ValueError).
- **Admin** (`client.admin`, admin key): audit logs, org usage/costs by
  service, invites, users, groups, roles, projects with API keys, rate
  limits, model and hosted-tool permissions, certificates, data retention,
  spend alerts.
- **Chat Completions**: unchanged shape; web search via
  `web_search_options` + gpt-5-search-api (200k context); cached tokens
  under `usage.prompt_tokens_details.cached_tokens` (different spelling
  than Responses).

---

## 11. Python SDK mechanics (openai 3.16.2)

- **The transport is HTTPX2.** `httpx2` installs with the SDK; legacy `httpx`
  does not, so an application that wants it declares it itself. Custom
  clients, transports, timeouts, URLs and limits take their `httpx2`
  equivalents: `DefaultHttpx2Client` / `DefaultAsyncHttpx2Client` keep the
  SDK's own pool and redirect defaults, and the `DefaultHttpxClient` names
  resolve to HTTPX2 clients. A legacy client can be injected as a
  runtime-only escape hatch, at the cost of static type checking, and is
  documented as temporary.
- **The exception trees are disjoint**: `httpx.HTTPError` and
  `httpx2.HTTPError` share no ancestry, so a handler written against one
  silently stops catching under the other. `Stream.__stream__` wraps in-band
  SSE `error` payloads into `APIError` and nothing else, so a transport
  failure *during iteration* surfaces as the raw `httpx2` error rather than
  `APIConnectionError` (openai 3.24.0, read from the installed wheel on
  2026-10-06, wraps it: `Stream._iter_events` turns an
  `httpx2.TimeoutException` into `APITimeoutError`, and an
  `httpx2.RequestError`, `ssl.SSLError` or `anyio.EndOfStream` into
  `APIConnectionError`). Which one arrives depends on the release, so catch
  both `httpx2.HTTPError` and `APIError` around stream consumption.
- **TLS trust is the operating system's**: HTTPX2 verifies against the OS
  trust store and the SDK does not install `certifi`. Minimal containers,
  TLS-inspecting corporate proxies and custom bundles need `SSL_CERT_FILE`
  or `SSL_CERT_DIR`, or an explicit `ssl.SSLContext` passed as `verify`.
- Client: `OpenAI(api_key | api_key_callable, organization, project,
  base_url, timeout=600s (connect 5s), max_retries=2, default_headers,
  http_client)`; env: OPENAI_API_KEY, OPENAI_ORG_ID, OPENAI_PROJECT_ID,
  OPENAI_BASE_URL, OPENAI_WEBHOOK_SECRET, OPENAI_CUSTOM_HEADERS,
  OPENAI_LOG=debug. Auth: `workload_identity` (k8s token, Azure managed
  identity, GCP id token, custom JWT) and `provider=bedrock(...)` (SigV4,
  Responses-on-Bedrock, Bedrock Runtime endpoint). Data residency is
  configurable through named endpoints. Async mirror `AsyncOpenAI`; the
  supported aiohttp extra is an HTTPX2-native transport
  (`DefaultAioHttpClient`).
- Retries (`_base_client.py`, `_constants.py`): 408, 409, 429, 5xx,
  timeouts and connection errors, 2 retries by default; `x-should-retry:
  true|false` overrides the status rule. `retry-after-ms`, then `retry-after`
  (seconds or an HTTP date), is honored up to 2 minutes, and a longer one
  means no retry at all; otherwise the wait is 0.5s doubling per retry, capped
  at 8s, less a random 0 to 25%. A non-GET request is given an idempotency key
  reused across its retries, but the OpenAI client names no header to send it
  in, so a retried POST goes out without one.
- Errors: `APIStatusError` subtypes (BadRequest 400, Authentication 401
  (+OAuthError), PermissionDenied 403, NotFound 404, Conflict 409,
  UnprocessableEntity 422, RateLimit 429, InternalServerError >= 500),
  `APIConnectionError`/`APITimeoutError`, `.request_id` from x-request-id.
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

## 12. Agents SDK (openai-agents 0.22.0), for context

Drives the Responses API underneath (Chat Completions optional). Core:
`Agent` (instructions static or callable, tools, handoffs, output_type,
guardrails, hooks, mcp_servers, prompt templates),
`Runner.run/run_sync/run_streamed` (session, previous_response_id,
auto_previous_response_id, conversation_id, max_turns default 10,
error_handlers, RunState for serializable human-in-the-loop pause/resume),
streaming as raw Responses events + run-item events + agent-updated events.
Tools: `@function_tool` (schema from signature + docstring, timeouts,
needs_approval, tool-level guardrails), hosted wrappers (WebSearchTool,
FileSearchTool, CodeInterpreterTool, ImageGenerationTool, ComputerTool,
HostedMCPTool, ShellTool with hosted containers + skills, ApplyPatchTool,
CustomTool, ToolSearchTool), agents-as-tools. Handoffs with input filters;
sessions (SQLite, OpenAI Conversations, compaction wrapper, SQLAlchemy,
Redis, encrypted, Dapr, MongoDB); guardrails with tripwires; ModelSettings
(auto-injected sha256 `prompt_cache_key`, `prompt_cache_retention`,
`context_management`, model retries); tracing to the OpenAI dashboard
(disable via OPENAI_AGENTS_DISABLE_TRACING; unavailable on ZDR); MCP
stdio/SSE/streamable-HTTP clients with tool filtering; sandbox agents
(manifests, snapshots, Docker/E2B/Modal/Daytona/... backends); realtime agents
and voice pipelines; Temporal integration. Default model `gpt-5.6-luna` (env
OPENAI_DEFAULT_MODEL). `agents.testing`,
`realtime.testing` and `voice.testing` drive workflows deterministically with
no provider request.

It requires `openai>=3.0.0,<4` and is HTTPX2-aware throughout its request,
response, transport and exception handling, and its local MCP clients speak
MCP SDK v2, whose custom HTTP transports are `httpx2`-owned. The httpx2
transport is the ecosystem's, not one library's.

Two pieces are worth reading as reference implementations of what minx builds
by hand:

- `ProgrammaticToolCallingTool` carries per-tool `allowed_callers`, structured
  function-tool outputs, and PTC integration with streaming, approvals and
  sessions. It is the first-class form of `toolkit._program_callable` and
  `executors._with_caller`, so it is what to check minx's caller round-trip
  against.
- Its run loop raises `ModelBehaviorError` on a non-streaming Response whose
  terminal status is `failed` or `incomplete`, and counts Responses requests
  that carry no usage block, which is what `SessionUsage.add` does when it
  counts the call and marks the session cost partial.
- `Agent.reset_tool_choice` defaults to true, so a forced `tool_choice`
  binds one tool round and the next call goes without it, "so that the agent
  doesn't enter an infinite loop of tool usage". minx drops
  `tool_choice: required` after a tool round for the same reason.

---

## 13. Empirical findings (live)

1. `shell` + `code_interpreter` in one request: 400
   `mutually_exclusive_parameters`. Not in any doc page fetched.
2. gpt-5.1 runs web_search and image_generation despite both guides
   omitting it from their supported-model lists (docs lag its Nov 2025
   launch).
3. Prefix cache hits cross processes and cache keys; the key is routing
   affinity, nothing more.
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
