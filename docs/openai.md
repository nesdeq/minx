# The OpenAI API, in full (verified 2026-07-06)

Complete capability reference for the OpenAI platform as researched for minx.
Sources: developers.openai.com docs and API reference (platform.openai.com
301s there), the `openai` 2.44.0 Python SDK source (OpenAPI-generated, read
from the wheel), the `openai-agents` 0.17.7 repo at HEAD, and live probing of
the production API with minx. Facts observed by running minx are tagged
**(live)**. Each section carries a **minx:** line stating where the project
leverages the capability, or why it does not.

---

## 1. Platform map

| API | Transport | Purpose |
|---|---|---|
| **Responses** `/v1/responses` | HTTP + SSE, WebSocket | The primary API: text, reasoning, all tools, state |
| Chat Completions `/v1/chat/completions` | HTTP + SSE | Legacy surface; still maintained |
| Conversations `/v1/conversations` | HTTP | Durable server-side threads for Responses |
| Realtime | WebSocket, SIP | Speech-to-speech (`gpt-realtime-2`), call control |
| Images `/v1/images` | HTTP | Direct generation/edit outside the tool loop |
| Audio | HTTP | TTS, transcription (incl. diarization), translation |
| Embeddings, Files, Uploads, Batches, Fine-tuning, Moderations, Models | HTTP | Classic platform services |
| Vector stores, Containers, Skills, Evals, Videos (Sora), Webhooks, Admin | HTTP | Tool backends, evaluation, media, org management |
| Assistants (`client.beta`) | HTTP | Legacy agent framework, superseded |

OpenAI's own decision rule: call the **Responses API directly** when one
model call plus tools and application-owned logic is enough; adopt the
**Agents SDK** when the framework should own orchestration (handoffs,
sessions, guardrails, tracing). A chat CLI is the first case.

**minx:** built directly on `client.responses` (engine.py); the Agents SDK
was studied (section 12) and its patterns mirrored (approval gates, error
strings back to the model, loop-until-no-work), not imported.

---

## 2. Models (July 2026)

Prices in USD per 1M tokens: input / cached input / output.

| Model | Context | Max out | Price | reasoning_effort | Cutoff |
|---|---|---|---|---|---|
| gpt-5.5 (flagship) | 1,050,000 | 128,000 | 5.00 / 0.50 / 30.00 | medium default; none..xhigh | 2025-12-01 |
| gpt-5.5-pro | 1,050,000 | 128,000 | 30.00 / n/a / 180.00 | high default; medium..xhigh | 2025-12-01 |
| gpt-5.4 | 1,050,000 | 128,000 | 2.50 / 0.25 / 15.00 | none default; +xhigh | 2025-08-31 |
| gpt-5.4-mini | 400,000 | 128,000 | 0.75 / 0.075 / 4.50 | | |
| gpt-5.4-nano | 400,000 | 128,000 | 0.20 / 0.02 / 1.25 | | |
| gpt-5.4-pro | 1,050,000 | 128,000 | 30.00 / n/a / 180.00 | | |
| gpt-5.2 | 400,000 | 128,000 | 1.75 / 0.175 / 14.00 | none default; +xhigh | 2025-08-31 |
| **gpt-5.1** (minx default) | 400,000 | 128,000 | 1.25 / 0.125 / 10.00 | **none default**; low/medium/high | 2024-09-30 |
| gpt-5.1-chat-latest | 128,000 | 16,384 | 1.25 / 0.125 / 10.00 | | |
| gpt-5.1-codex / -codex-max | 400,000 | 128,000 | 1.25 / 0.125 / 10.00 | xhigh exists after codex-max | |
| gpt-5.1-codex-mini | 400,000 | 128,000 | 0.25 / 0.025 / 2.00 | | |
| gpt-5-pro | | | | high only; Responses-only | |

Also current: gpt-5.2-pro, gpt-5.2-chat-latest, gpt-5.3-chat-latest,
gpt-5.2-codex (2026-01-14), gpt-5.3-codex (2026-02-24), the gpt-5/gpt-4.1/
gpt-4o legacy families, o-series (o3, o3-pro, o4-mini, deep-research
variants), `computer-use-preview`, `gpt-5-search-api` (Chat Completions web
search, 200k context). Image models: gpt-image-2 (2026-04-21), gpt-image-1.5,
gpt-image-1, gpt-image-1-mini, chatgpt-image-latest, dall-e-2/3. Realtime:
gpt-realtime-2. Video: sora-2, sora-2-pro. Flagged unverified: gpt-5.1-mini
(in the API enum, no model page), gpt-5.1-nano (no first-party trace).

Parameter compatibility rules:

- gpt-5.1 and later: `temperature`, `top_p`, `logprobs` are honored **only
  when reasoning effort is none**; `minimal` effort is gpt-5-era only.
- o-series: omit `temperature`, `top_p`, penalties, `logit_bias`,
  `max_tokens` entirely (use `max_output_tokens`); no parallel tool calls.
- Models before gpt-5.1 default to `medium` effort and reject `none`.
- Deprecations in flight: gpt-4o-search-preview shuts down 2026-07-23,
  o4-mini 2026-10-23.

**minx:** settings.py holds the vocabulary, price table, and the
sampling-only-at-none guard (`Settings.sampling_allowed`); ui.py computes
per-turn and session cost from it. Any model id is accepted; unpriced ones
degrade to token-only reporting.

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
| `reasoning` | `{effort: none..xhigh, summary: auto\|concise\|detailed, context: auto\|current_turn\|all_turns}` (`generate_summary` deprecated) |
| `text` | `{verbosity: low\|medium\|high, format: {type: text} \| {type: json_schema, name, schema, strict, description} \| {type: json_object}}` |
| `max_output_tokens` | Min 16, includes reasoning tokens |
| `max_tool_calls` | Cap across built-in tool calls in one response |
| `include` | `file_search_call.results`, `web_search_call.results`, `web_search_call.action.sources`, `message.input_image.image_url`, `computer_call_output.output.image_url`, `code_interpreter_call.outputs`, `reasoning.encrypted_content`, `message.output_text.logprobs` |
| `parallel_tool_calls` | Default true; unsupported at gpt-5 `minimal` effort and on o-series; never with custom tools |
| `tool_choice` | `auto` / `none` / `required` / forced `{type: function\|custom\|mcp\|image_generation\|..., name?}` / `{type: allowed_tools, mode: auto\|required, tools: [...]}` |
| `tools` | Section 7 |
| `prompt` | Stored prompt template `{id, version, variables}` |
| `prompt_cache_key` | Cache routing hint, replaces `user` (section 5) |
| `prompt_cache_retention` | `in_memory` or `24h` (section 5) |
| `safety_identifier` | Hashed end-user id, max 64 chars (abuse attribution) |
| `service_tier` | `auto` / `default` / `flex` / `scale` / `priority` |
| `metadata` | 16 pairs, key <= 64 chars, value <= 512 chars |
| `temperature`, `top_p`, `top_logprobs` | Model-conditional (section 2) |
| `context_management` | `[{type: compaction, compact_threshold >= 1000}]`, server-side auto-compaction |
| `moderation` | `{model}`, e.g. omni-moderation-latest, applied to input and output |
| `truncation` | **Deprecated** (`auto` / `disabled`) |
| `user` | **Deprecated**, split into `safety_identifier` + `prompt_cache_key` |

Resource methods beyond `create`: `retrieve` (with re-streaming),
`delete`, `cancel` (background), `parse` (structured outputs into pydantic),
`stream` (helper manager), `compact` (returns user messages + one compaction
item), `input_tokens.count` (pre-flight token counting; quirk: accepts a
`personality` param that create lacks), `input_items.list` (paginated, limit
1..100 default 20), and `connect` (a persistent Responses WebSocket where you
send `response.create` events; auto-reconnect, queue cap 1,048,576).

**minx:** engine.py `build_request` assembles model, instructions, input,
include, max_output_tokens, parallel_tool_calls, prompt_cache_key,
prompt_cache_retention, reasoning (effort + summary + context), service_tier,
temperature/top_p (gated), text.verbosity, tool_choice, tools, plus the
state extras. `/tokens` uses `input_tokens.count` (live: 6,000 for the
default prefix), `/compact` uses `responses.compact` (live: 4 items -> 3,
context preserved). Not leveraged: `background` + `cancel` (a blocking CLI
turn has no detached work), `prompt` templates (instructions are local),
`metadata`/`safety_identifier` (single-user tool), WebSocket `connect`
(HTTP+SSE is the reference transport), `context_management` (manual
`/compact` demonstrates the mechanism explicitly), `moderation`,
`text.format` (a REPL wants prose; `parse` documented in section 8).

---

## 4. Response object and conversation state

Response: `id`, `status` (`completed` / `failed` / `in_progress` /
`cancelled` / `queued` / `incomplete`), `error {code, message}`,
`incomplete_details {reason: max_output_tokens | content_filter}`, `output`
(item array), `output_text` (SDK convenience concatenation), echo of request
params, and `usage {input_tokens, input_tokens_details.cached_tokens,
output_tokens, output_tokens_details.reasoning_tokens, total_tokens}`.

Output item types: `message` (content: `output_text` with `annotations` +
`logprobs`, or `refusal`), `reasoning` (summary, optional raw content,
`encrypted_content` when included), `function_call`, `custom_tool_call`,
`web_search_call`, `file_search_call`, `image_generation_call`,
`code_interpreter_call`, `shell_call`, `local_shell_call`,
`apply_patch_call`, `computer_call`, `mcp_call`, `mcp_list_tools`,
`mcp_approval_request`, `compaction`, tool_search call items. Every output
item can be echoed back verbatim as an input item.

The three official state patterns:

1. **Chain**: send only new items + `previous_response_id`. Server replays
   history; all replayed tokens bill as input (cache-discounted). Responses
   persist 30 days.
2. **Stateless**: `store: false`, resend full history each call, echo ALL
   output items back including reasoning items
   (`include: ["reasoning.encrypted_content"]`). The ZDR-compatible pattern.
3. **Conversations API**: `client.conversations.create()` (seed <= 20 items,
   metadata) then `conversation=conv_...`. Items CRUD via
   `conversations.items.*`. No 30-day TTL. (live) Cross-turn recall works;
   a 2-turn probe showed 0 cached tokens on conversation-expanded history,
   unlike chain mode.

**minx:** conversation.py implements all three behind one interface
(`build_input` / `request_extras` / `commit` / `reset`); `--state` and
`/state` switch live. State advances only on `status == "completed"`, so an
interrupted stream never corrupts a thread. (live) All three verified,
including stateless reasoning-item passback with encrypted content.

---

## 5. Prompt caching

- Automatic prefix caching on every request, no fee, no opt-in. Minimum
  1024 prompt tokens, then 128-token increments. Requests route by a hash of
  roughly the first 256 tokens.
- A cache hit needs a byte-exact prefix: instructions, tool definitions
  (identical bytes, identical order), schemas, images, history ordering.
- `prompt_cache_key` steers routing only; cache identity is the prefix
  itself. (live) Different minx processes with different keys but the same
  prefix hit each other's cache. Keep one prefix+key combination under
  about 15 requests/minute or it overflows to other machines.
- `prompt_cache_retention`: `in_memory` (5..10 min idle, max 1h) or `24h`
  (GPU-local offload, free, released 2025-11-13). Defaults since 2026-05-29:
  non-ZDR orgs get `24h`, ZDR orgs `in_memory`. gpt-5.5 models accept only
  `24h`.
- Cached input bills at 10% of the regular rate (gpt-5.1: 0.125 vs 1.25).
  Reported in `usage.input_tokens_details.cached_tokens`, available on the
  streaming `response.completed` event. Applies to server-expanded chain
  history too.
- Best practices: durable content first, append-only history, stable tool
  arrays (restrict per-turn with `allowed_tools` instead of mutating
  `tools`), one key per session/user.

**minx:** settings.py mints a per-session `prompt_cache_key` and defaults
retention to `24h`; toolkit.py freezes tool order; engine.py assembles the
prefix identically every call; ui.py prints cached tokens and discounted
cost per call. (live) Turn 2 onward: 5,888 of ~6,000 tokens cached, observed
call cost $0.0078 -> $0.0010; a 4-call MCP turn cached 24,576 of 26,520.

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
  `response.mcp_list_tools.*`. shell and apply_patch have **no dedicated
  events** (generic item events only, verified absent in the SDK union).
- Audio: `response.audio.delta` / `.done`, `response.audio.transcript.*`.

**minx:** events.py is a pure event-type dispatch: text deltas stream raw,
reasoning summaries render dim, tool progress becomes status lines, partial
images and finals are written to disk mid-stream, annotations are collected
for the citation block, and the final Response is taken from the terminal
event. Unknown event types are ignored for forward compatibility. Ctrl+C
closes the stream without committing state.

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
**minx:** tools/builtin_tools.py ships four strict tools (`get_local_time`,
`read_file`, `list_dir`, `calc`); executors.py runs the loop, returning
error strings to the model on failure. (live) Verified.

### 7.2 Custom tools (freeform + grammar)
`{type: custom, name, description, format: {type: text} | {type: grammar,
syntax: lark|regex, definition}}`. Input arrives as raw text in
`custom_tool_call.input`; reply with `custom_tool_call_output`. No parallel
tool calling.
**minx:** `run_python` (raw source in, approval-gated local execution,
stdout/stderr/exit code back). (live) Verified. Grammar format documented,
not shipped (no natural grammar-constrained tool in a chat REPL).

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
**minx:** enabled by default; `--search-context`, `--allow-domain`,
`--block-domain`, `/set web_context`; sources included and rendered as a
numbered list; the 0.01 per call surcharge lands in the cost line. Not
leveraged: `user_location`, image search, `external_web_access`,
`return_token_budget` (niche knobs; wiring points exist in toolkit.py).

### 7.4 Image generation
`{type: image_generation}` executing gpt-image models server-side (tool
default gpt-image-1; gpt-image-2 is newest). Params: `model`, `action:
generate|edit|auto`, `size` (auto, 1024x1024, 1024x1536, 1536x1024;
gpt-image-2 takes arbitrary WxH with edges divisible by 16, max edge 3840,
aspect within 3:1, total pixels 655,360..8,294,400), `quality:
low|medium|high|auto`, `output_format: png|webp|jpeg`,
`output_compression 0..100`, `background: transparent|opaque|auto`
(gpt-image-2 rejects transparent), `input_fidelity: low|high` (not on mini;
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
**minx:** enabled by default; full knob set via `--image-*` flags and
`/image`; partials and finals stream to `minx-out/` mid-response; `/attach`
feeds input images for edits. (live) Verified end to end including a
red-square -> blue-square edit through the chain. Not leveraged:
`input_image_mask` (no mask-drawing UI in a terminal).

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
request: 400 `mutually_exclusive_parameters`. Undocumented.
**minx:** local environment, on by default, approval-gated; honors
`timeout_ms` as a per-action deadline and truncates to `max_output_length`,
echoing it back; declines return exit_code 1 with an explanatory stderr.
(live) Verified. Hosted containers and skills not leveraged: minx's value is
the client-side execution contract; hosted shell has no client work to
demonstrate beyond code_interpreter's.

### 7.6 apply_patch
`{type: apply_patch}`. Emits `apply_patch_call {call_id, operation:
{type: create_file|update_file|delete_file, path, diff?}}` with V4A diffs:
`+`/`-`/space line prefixes, `@@ anchor` lines scoping a context-search
cursor, hunks located by fuzzy context match (exact, then rstrip, then
strip), `*** End of File` for tail-anchored hunks, create_file diffs are
all-`+` lines. Application is client-side; reply
`apply_patch_call_output {call_id, status: completed|failed, output?}`,
exactly one per call_id. Models: gpt-5.5, 5.4, 5.2, 5.1.
**minx:** apply_patch.py is a faithful V4A engine (ported semantics from the
openai-agents reference, unit-tested: fuzzy matching, anchors, EOF hunks,
trailing-newline terminator handling); executors.py shows the diff,
confirms, applies, reports failure messages back. (live) Verified on disk.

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
minutes; sessions bill 0.03 (1g) to 1.92 (64g) per 20-minute session,
5-minute minimum; 100 RPM per org.
**minx:** `--tool code_interpreter` or `/tool code_interpreter on` (auto
container, `--ci-memory`); streamed code renders dim; cited artifacts are
auto-downloaded to `minx-out/` before the container expires. (live)
Verified (Fibonacci in-container, answer 4181). The shell conflict is
enforced at toggle time.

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
0.10/GB/day after 1 GB free.
**minx:** `/files add <path>` creates the store lazily and uploads;
`/files store <id>` attaches an existing store; the tool auto-enables and
results are included. (live) Store creation blocked by this key's missing
`vector_store.write` scope; the code path is shape-verified, the error path
verified live, and attach-by-id remains usable.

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
reason?}`.
**minx:** `--mcp 'label=url[;auth=TOKEN][;approve=never]'` and `/mcp
add/rm`; approvals default to always and render the exact arguments before
the y/N gate; declines carry a reason. (live) Verified against a public
server: list -> approval -> call -> answer, heavily cache-discounted.
Connectors/tunnels not exercised (need OAuth tokens/tunnel ids), same code
path.

### 7.10 Computer use
GA `{type: computer}` tool: batched `computer_call.actions[]` (screenshot,
click, type, scroll, ...) answered with `computer_call_output` containing a
`computer_screenshot` (prefer `detail: original`); legacy
`computer_use_preview` tool (`display_width/height`, `environment:
windows|mac|linux|ubuntu|browser`) and `computer-use-preview` model remain
with a migration path.
**minx: not leveraged.** Driving it requires a real display/browser driver
(Playwright or a VM); that is an application in itself, not a chat REPL
capability. Documented exclusion.

### 7.11 Tool search (deferred tools)
`{type: tool_search, execution: server|client, description?, parameters?}`
plus `defer_loading: true` on function/custom/MCP definitions and
`{type: namespace}` grouping: the model searches and loads tool definitions
on demand instead of paying for all of them upfront. gpt-5.4 and later only.
**minx: not leveraged** (default model is gpt-5.1); the `defer_loading`
field is documented here for when the default moves.

### 7.12 Skills
Not a standalone tool: `skills` arrays on shell environments, entries
`SkillReference {skill_id, version}` or inline bundles; managed via
`client.skills` (CRUD + versions + content). Hosted-shell feature.
**minx: not leveraged** (hosted shell not used; see 7.5).

---

## 8. Structured outputs

`text.format = {type: json_schema, name, schema, strict: true}` constrains
output server-side; `client.responses.parse(text_format=PydanticModel)`
wraps it and returns `ParsedResponse.output_parsed`. Grammar-constrained
text also exists as shared response formats (lark/regex, plus a python
variant). Chat Completions mirrors with `chat.completions.parse`
(`LengthFinishReasonError` / `ContentFilterFinishReasonError` on bad finish
reasons).
**minx: not leveraged** in the REPL loop (a chat surface wants prose, and
strict schemas are demonstrated by every function tool); `parse` is the
documented route when a caller needs typed answers.

---

## 9. Prompt caching economics observed (live)

| Scenario | Input | Cached | Call cost |
|---|---|---|---|
| Turn 1, cold prefix | 5,996 | 0 | $0.0076 |
| Turn 2, same session | 6,016 | 5,888 | $0.0010 |
| Tool loop call 2 | 6,057 | 5,888 | $0.0012 |
| Cross-process, warm prefix | 6,020 | 3,840 | $0.0036 |
| 4-call MCP turn total | 26,520 | 24,576 | $0.0074 |

The whole live test campaign (streaming, tools, images, containers, MCP,
three state modes) cost about $0.15.

---

## 10. The rest of the platform (inventory)

- **Images API** (`client.images`): `generate` (prompt, model, n, quality
  standard/hd/low/medium/high/auto, size incl. dall-e sizes and gpt-image-2
  arbitrary sizes, background, moderation, output_format/compression,
  partial_images + `stream=True`, style for dall-e-3, response_format url
  only for dall-e), `edit` (up to 16 input files < 50 MB, mask,
  input_fidelity; docstring default gpt-image-1.5), `create_variation`
  (dall-e-2). Differs from the tool: direct call, `ImagesResponse`, no
  model-decided invocation. **minx:** tool route only; the direct API
  duplicates it without the agentic loop.
- **Audio**: `audio.speech` (tts-1, tts-1-hd, gpt-4o-mini-tts snapshots),
  `audio.transcriptions` (whisper-1, gpt-4o-transcribe family incl.
  diarization), `audio.translations`. **minx:** out of scope (text CLI).
- **Embeddings, Files, Uploads (multipart), Batches, Moderations, Models**:
  classic services; files feed vision/vector stores; moderations run
  omni-moderation-latest. **minx:** files used implicitly via vector store
  upload; others out of scope.
- **Fine-tuning**: jobs (+pause/resume, checkpoints, permissions), alpha
  graders (supervised/DPO/reinforcement). **minx:** out of scope.
- **Realtime**: `client.realtime.connect()` WebSocket with auto-reconnect,
  `client_secrets` for browser auth, SIP call control
  (accept/reject/refer/hangup), model gpt-realtime-2. **minx:** out of
  scope (speech).
- **Videos (Sora)**: create/remix/edit/extend/create_character/download,
  sora-2 and sora-2-pro. **minx:** out of scope.
- **Evals**: eval definitions, runs, per-item outputs, grader types.
  **minx:** out of scope.
- **Webhooks**: `client.webhooks.unwrap/verify_signature` (HMAC-SHA256 over
  `id.timestamp.body`, `whsec_` secrets, 300s tolerance; raises
  `InvalidWebhookSignatureError`, a ValueError). **minx:** no server
  surface.
- **Admin** (`client.admin`, admin key): audit logs, org usage/costs by
  service, invites, users, groups, roles, projects with API keys, rate
  limits, model and hosted-tool permissions, certificates, data retention,
  spend alerts. **minx:** out of scope.
- **Chat Completions**: unchanged shape; web search via
  `web_search_options` + gpt-5-search-api; cached tokens under
  `usage.prompt_tokens_details.cached_tokens` (different spelling than
  Responses). **minx:** superseded by Responses.

---

## 11. Python SDK mechanics (openai 2.44.0)

- Client: `OpenAI(api_key | api_key_callable, organization, project,
  base_url, timeout=600s (connect 5s), max_retries=2, default_headers,
  http_client)`; env: OPENAI_API_KEY, OPENAI_ORG_ID, OPENAI_PROJECT_ID,
  OPENAI_BASE_URL, OPENAI_WEBHOOK_SECRET, OPENAI_CUSTOM_HEADERS,
  OPENAI_LOG=debug. New auth: `workload_identity` (k8s token, Azure managed
  identity, GCP id token, custom JWT) and `provider=bedrock(...)` (SigV4,
  Responses-on-Bedrock). Async mirror `AsyncOpenAI`; optional aiohttp
  backend.
- Retries: 408/409/429/5xx + connection errors, `x-should-retry` override,
  `retry-after` honored up to 60s, exponential 0.5s..8s with 25% jitter,
  idempotency keys on retried POSTs.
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

**minx:** default client (env key), SDK retries kept, `APIStatusError`
handling with request ids in engine.py, `output_text` for transcripts,
`warnings=False` at all three dump sites.

---

## 12. Agents SDK (openai-agents 0.17.7), for context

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
(0.14.0: manifests, snapshots, Docker/E2B/Modal/Daytona/... backends);
realtime agents and voice pipelines; Temporal integration. Default model:
gpt-5.4-mini (env OPENAI_DEFAULT_MODEL).

**minx:** intentionally not a dependency (section 1). Patterns adopted:
approval-gated side effects, tool errors returned as model-readable
strings, the run-until-no-work loop, stable cache keys.

---

## 13. Empirical findings unique to this project (live)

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

---

## 14. Capability -> minx map

| Capability | Status | Where |
|---|---|---|
| Responses create + streaming | leveraged | engine.py, events.py |
| Prompt caching (key, retention, stats) | leveraged | settings.py, engine.py, ui.py |
| Chain / stateless / conversation state | leveraged | conversation.py, `--state`, `/state` |
| Reasoning effort/summary/context, verbosity | leveraged | `--effort`, `/effort`, `/set` |
| Function calling (strict) | leveraged | tools/builtin_tools.py, tools/executors.py |
| Custom tool (freeform) | leveraged | run_python |
| Web search + citations + sources | leveraged | toolkit.py, events.py, ui.py |
| Image generation + partials + edits + input images | leveraged | core/toolkit.py, core/events.py, core/content.py |
| Local shell contract | leveraged | executors.py |
| apply_patch + V4A engine | leveraged | apply_patch.py, executors.py |
| Code interpreter + artifact download | leveraged | toolkit.py, stores.py |
| File search + vector stores | leveraged (scope-limited live) | stores.py, `/files` |
| Remote MCP + approvals | leveraged | toolkit.py, executors.py, `/mcp` |
| input_tokens.count | leveraged | `/tokens` |
| responses.compact | leveraged | `/compact` |
| Usage + pricing accounting | leveraged | ui.py, conversation.py |
| tool_choice / parallel_tool_calls / service_tier / max_output_tokens | leveraged | flags + `/set` |
| Structured outputs (parse) | documented, not wired | section 8 |
| Background mode, WebSocket transport, prompt templates | documented, not wired | section 3 |
| Computer use, tool_search, skills | documented, excluded by design | sections 7.10..7.12 |
| Images/Audio/Realtime/Sora/Evals/Admin/... | documented, out of scope | section 10 |
