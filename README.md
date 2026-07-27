# minx

OpenAI Responses API chat harness, CLI only. Default model: `gpt-5.1`.
Codebase and design guide: [docs/docu_codebase.md](docs/docu_codebase.md).
OpenAI API reference: [docs/docu_openai.md](docs/docu_openai.md). mem0
library analysis: [docs/docu_mem0.md](docs/docu_mem0.md).

## Setup

```sh
python -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python -m spacy download en_core_web_sm   # entity linking model
export OPENAI_API_KEY=sk-...
```

Or `./install.sh`: uv-based, and it puts a `minx` launcher in `~/.local/bin`.

## Run

```sh
.venv/bin/minx                 # REPL
.venv/bin/minx -p "question"   # one-shot
.venv/bin/minx --help          # all flags
```

## Layout

```
src/minx/
├── cli.py, commands.py, settings.py, ui.py    entry, REPL commands, config, terminal
├── core/     engine, conversation, events, markdown, toolkit, stores, content
├── tools/    executors, builtin_tools, usertools, apply_patch, news
└── memory/   facade + mem0 backend (single store, tiered entries)
tests/        pytest suite (offline parts)
docs/         codebase guide, API reference, memory design
```

## Architecture invariants

- **Stateless only.** Every call sends `store: false` with the full item
  history (reasoning items round-trip as OpenAI-encrypted blobs). Nothing
  retrievable is stored at OpenAI.
- **Memory is mem0+auto, ride or die.** One embedded-Qdrant store under
  `~/.minx/`, always on, auto-extraction always on. There is no off switch,
  no file backend, no fallback: when the store cannot open (a second minx
  holds it), startup fails with an error, exactly like a bad API key.

## Features

| Feature | Default | Control |
|---|---|---|
| Streaming (text, reasoning, tool status) | on; reasoning summaries hidden | `--reasoning`, `/reasoning on` |
| Prompt caching (`prompt_cache_key`, `24h` retention, stats) | on | `/set cache_retention` |
| Stateless threading (`store=false`, encrypted reasoning passback) | always | (no switch) |
| Auto-compact: history compacts at 80% of the context window + overflow recovery | on | `--auto-compact`, `/set auto_compact` |
| Function tools (strict): get_local_time, read_file, list_dir, calc | on | `/tool functions` |
| Model-created tools: `create_tool`, persisted in `~/.minx/tools/` | on (creation always prompts) | `--no-usertools`, `/tool rm <name>` |
| Custom tool: `run_python` (approval-gated) | on | `/tool python` |
| Web search + citations + sources | on | `--search-context`, `--allow-domain`, `--block-domain` |
| RSS news bangs: `!news` `!games` `!finance` -> `fetch_news` (curated feeds) | on | `/tool news` |
| Image gen (edits, input images) -> `minx-out/` | on | `--image-*`, `/image`, `/attach` |
| Local shell (approval-gated, live output, `b` backgrounds the call, timeout_ms, max_output_length) | on | `/tool shell`, `/jobs`, `check_job` |
| apply_patch (V4A engine, approval-gated) | on | `/tool apply_patch` |
| Code interpreter (auto container, artifact download) | off | `--tool code_interpreter`, `--ci-memory` |
| File search (vector stores) | off | `/files add <path>`, `/files store <id>` |
| Remote MCP + approval flow | off | `--mcp 'label=url[;auth=T][;approve=never]'`, `/mcp` |
| Reasoning effort / verbosity / summaries | effort `medium`, verbosity `low`, summaries hidden | `--effort`, `--verbosity`, `--summary` |
| Cost + token accounting | per-turn line off; session totals on | `--stats`, `/stats`, `/usage`, `/tokens`, `/compact` |
| Memory: core digest (in instructions) + tiered mem0 archive + tools | always on | `/memory`, `/remember`, `--memory-dir`, `--memory-user` |
| Memory auto-extraction (mem0, post-turn, background, tier `auto`) | always on | (no switch) |
| JSONL wire log | off | `--log-json`, `/json on` |
| Auto-approve side effects | off | `-y` |

## Memory in one paragraph

One mem0 store; every entry carries a tier. `core` entries form the digest
that rides the instructions of every request, so the model always knows the
durable facts without searching; `saved` entries are explicit archive saves;
`auto` entries are post-turn extractions, marked as machine-inferred in every
search result. The model's `save_memory(content, core, replaces)` deletes the
entries matching `replaces` before adding, so a corrected fact removes its
contradiction instead of coexisting with it, and a core save pushes the fresh
digest into the very next request. `search_memory` failures surface as
failures (one retry, then a visible error), never as "0 hits"; an empty query
lists the newest entries. Humans operate the store via `/memory
list|search|add|core|forget|reload` and `/remember`.

## Slash commands

`/help /exit /quit /new /model /effort /verbosity /summary /reasoning /system
/tools /tool /image /mcp /files /attach /memory /remember /set /jobs /tokens
/compact /stats /usage /id /json /save`

## Constraints

- `shell` + `code_interpreter`: rejected by the API in one request; minx auto-swaps.
- `temperature` / `top_p`: honored only at reasoning effort `none` (gpt-5.1+).
- file_search store creation needs the `vector_store.write` key scope.
- Web search: $10 / 1k calls. Containers: billed per 20 min session.
- Tool toggles change the prompt prefix: cache restarts next call. A core
  memory save does the same, by design (the digest must be current).
- Excluded: `computer_use` (needs display driver), `tool_search` (gpt-5.4+).
- Memory lives in `~/.minx/` (embedded Qdrant + SQLite history). The store is
  single-writer: a second concurrent minx on the same memory dir fails at
  startup.

## Limits

A limit that fires states its value in its runtime message.

| Limit | Value | At the limit |
|---|---|---|
| Memory flush on exit (`memory.FLUSH_JOIN_SECONDS`) | 90 s, shared by all pending writes | still-hung writes abandoned with a warning |
| Memory lock wait (`memory.LOCK_WAIT_SECONDS`) | 45 s | memory calls return "memory is busy" |
| mem0 list/forget page (`backends.GET_ALL_TOP_K`) | 1,000 entries | overrun disclosed in the output |
| Empty-query listing (`backends.RECENT_DEFAULT`) | 20 entries (mem0's search top_k default) | `max_results` overrides per call |
| `calc` runtime (`builtin_tools.CALC_TIMEOUT_SECONDS`) | 10 s | subprocess killed |
| `run_python` / user tool runtime (`builtin_tools.PYTHON_TIMEOUT_SECONDS`) | 180 s | subprocess killed; error points at the shell tool |
| Shell output capture (`executors.SHELL_CAPTURE_LIMIT`) | 2,000,000 chars per stream | capture truncates with a marker; terminal tee uncapped |
| Shell reader drain (`executors.READER_DRAIN_SECONDS`) | 5 s after the command exits | a surviving background process holding the pipe is abandoned, noted in stderr |
| Job log read (`jobs.LOG_TAIL_BYTES`) | last 2,000,000 bytes | `/jobs` and `check_job` read the tail, marked |
| News fetch (`news.py`) | 15 s per feed, 20 s per batch, 10 workers | overdue feeds dropped; header reports "N/M feeds answered" |
| Feed body (`news.FEED_BYTE_LIMIT`) | 10,000,000 bytes decompressed | feed dropped; a compressed response cannot expand without bound |
| Feed redirects (`news.FEED_MAX_REDIRECTS`) | 5 hops | every hop re-checked: a feed host may not redirect to a private address |
| Attachment size (`content.ATTACHMENT_LIMIT_BYTES`, `IMAGE_LIMIT_BYTES`) | 50 MB per document, 512 MB per image | refused locally before upload |
| User tool name | 64 chars (API function-name bound) | `create_tool` rejects with the pattern |
| Stall notice (`Settings.stall_notice_seconds`) | 5 s default | `--stall-notice`, `/set stall_notice`, 0 disables |
| Auto-compact (`Settings.auto_compact_threshold`) | 0.8 of the context window | `--auto-compact`, `/set auto_compact`, 0 disables |

Per-call bounds set by the model, honored not defined by minx: shell
`timeout_ms` and `max_output_length`, `check_job` `max_output_length`,
`search_memory` `max_results`.
