# minx

OpenAI Responses API chat harness, CLI only. Default model: `gpt-5.6-luna`.
Every switch, by category: [docs/switches.md](docs/switches.md).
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
.venv/bin/minx                       # REPL
.venv/bin/minx --prompt "question"   # one-shot
.venv/bin/minx --help                # all flags
```

## Layout

```
src/minx/
├── cli.py, commands.py, settings.py, ui.py    entry, REPL commands, config, terminal
├── core/     engine, conversation, events, markdown, toolkit, stores, content
├── tools/    executors, builtin_tools, usertools, apply_patch, jobs, news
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
| Model-created tools: `create_tool`, persisted in `~/.minx/tools/` | on (creation prompts unless `--auto`) | `--no-usertools`, `/tool rm <name>` |
| Custom tool: `run_python` (approval-gated) | on | `/tool python` |
| Web search + citations + sources | on | `--web-context`, `--allow-domain`, `--block-domain` |
| RSS news bangs: `!news` `!games` `!finance` -> `fetch_news` (curated feeds) | on | `/tool news` |
| Image gen (edits, input images) -> the day's output folder | on | `--image-*`, `/image`, `/attach` |
| Local shell (approval-gated, live output, `b` backgrounds the call, timeout_ms, max_output_length) | on | `/tool shell`, `--auto`, `/jobs`, `check_job` |
| apply_patch (V4A engine, approval-gated) | on | `/tool apply_patch` |
| Code interpreter (auto container, artifact download) | off | `--tool code_interpreter`, `--ci-memory` |
| Programmatic tool calling: a hosted JS runtime drives minx's own tools in loops and parallel (gpt-5.6+) | off | `--tool programmatic_tool_calling` |
| File search (vector stores) | off | `/files add <path>`, `/files store <id>` |
| Remote MCP + approval flow | off | `--mcp 'label=url[;auth=T][;approve=never]'`, `/mcp` |
| Reasoning effort / verbosity / summaries | effort `high`, verbosity `low`, summaries hidden | `--effort`, `--verbosity`, `--summary` |
| Cost + token accounting | per-turn line off; session totals on | `--stats`, `/stats`, `/usage`, `/tokens`, `/compact` |
| Memory: core digest (in instructions) + tiered mem0 archive + tools | always on | `/memory`, `/remember`, `--memory-dir`, `--memory-user` |
| Memory auto-extraction (mem0, post-turn, background, tier `auto`) | always on | (no switch) |
| Save the last reply to the output folder as `<title>.md`, titled by the model, or the whole transcript owner-only under a timestamp | on | `/save [name]`, `/save all` |
| JSONL wire log | off | `--log-json`, `/json on` |
| Auto-approve side effects | off | `--yes` |
| Answer every gate unasked: shell calls to the background, everything else approved | off | `--auto` |

## Memory in one paragraph

One mem0 store; every entry carries a tier. `core` entries form the digest
that rides the instructions of every request, so the model always knows the
durable facts without searching; `saved` entries are explicit archive saves;
`auto` entries are post-turn extractions, marked as machine-inferred in every
search result. The model's `save_memory(content, core, replaces)` adds the fact, then deletes
the entries matching `replaces`, so a corrected fact removes its contradiction
instead of coexisting with it, and a core save pushes the fresh digest into the
very next request. `search_memory` failures surface as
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
- Web search: $10 / 1k calls. Containers: billed per minute, 5-minute minimum.
- Tool toggles change the prompt prefix: cache restarts next call. A core
  memory save does the same, by design (the digest must be current).
- Excluded: `computer_use` (needs display driver), `tool_search` (gpt-5.4+).
- Memory lives in `~/.minx/` (embedded Qdrant + SQLite history). The store is
  single-writer: a second concurrent minx on the same memory dir fails at
  startup.
- Everything minx produces lands in `~/.minx/output/<yyyymmdd>/`, the folder
  for the day the session started: images, container downloads, job logs, JSONL
  wire logs, and saved replies. It is also the working directory of every shell
  command, background job, Python run, user tool, and patch, and relative paths
  in `read_file`, `list_dir`, and `apply_patch` resolve against it, so whatever
  a script writes or downloads lands there too. The instructions name the path,
  so the model reaches elsewhere only by an absolute path. Startup points
  `~/Offline/MINX` at `~/.minx/output`, creating the symlink when nothing holds
  that path. `--out-dir` overrides the scheme.
- `/save` writes only the last reply, as `<title>.md` in that folder; the title
  comes from a structured-output call on the reply's content, a taken name gets
  a numbered sibling, and a failed call falls back to a timestamp. `/save
  <name>` skips the call and writes where you say, relative to the folder.
  `/save all` writes the whole transcript as `transcript-<stamp>.md`, owner-only
  like the wire log, since it is a full unredacted record of the session.

## Limits

minx defines two numbers of its own. Everything else that bounds a run is
either the caller's, a published API figure, or derived from the data.

| Limit | Value | At the limit |
|---|---|---|
| Stall notice (`Settings.stall_notice_seconds`) | 5 s | `--stall-notice`, `/set stall_notice`, 0 disables |
| Auto-compact (`Settings.auto_compact_threshold`) | 0.8 of the context window | `--auto-compact`, `/set auto_compact`, 0 disables |

**Set by the caller, honored not invented.** Shell `timeout_ms` and
`max_output_length` (per command, per the API contract), `check_job`
`max_output_length`, `search_memory` `max_results`. A shell command's captured
output is bounded only by the `max_output_length` the model asked for; with
none set it gets everything, and the terminal tee is always whole.

**Published API figures**, carrying their source in a comment: model prices and
context windows (`settings.py`, verified 2026-08-30), the `>272K` long-context
pricing tier, the `1.25x` cache-write rate on gpt-5.6, `$10/1k` web searches,
50 MB per document and 512 MB of image payload (`content.py`), the
128-character function-name bound (`usertools.py`), and
text-embedding-3-small's 1536 dimensions.

**Derived, not chosen.** A memory listing pages at the collection's own point
count, so it is complete rather than capped. `calc`, `run_python` and user tools
run to completion under a subprocess and end on Ctrl+C. Memory writes are waited
out rather than deadlined; Ctrl+C abandons them. A shell command's output is
read until the command exits, not until its pipe closes. Feeds get one thread
each, bounded by httpx2's own timeout and redirect limit, and are requested
uncompressed so a small response cannot inflate without bound.
