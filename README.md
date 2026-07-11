# minx

OpenAI Responses API chat harness, CLI only. Default model: `gpt-5.1`.
Deep reference: [docs/openai.md](docs/openai.md). Memory design:
[docs/mem0plan.md](docs/mem0plan.md).

## Setup

```sh
python -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python -m spacy download en_core_web_sm   # entity linking model
export OPENAI_API_KEY=sk-...
```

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
└── memory/   facade + backends (file digest/log, mem0 archive)
tests/        pytest suite (offline parts)
docs/         API research and design notes
```

## Features

| Feature | Default | Control |
|---|---|---|
| Streaming (text, reasoning, tool status, partial images) | on; reasoning summaries hidden | `--reasoning`, `/reasoning on` |
| Prompt caching (`prompt_cache_key`, `24h` retention, stats) | on | `/set cache_retention` |
| State: `stateless` / `chain` / `conversation` | stateless (nothing retrievable stored at OpenAI) | `--state`, `/state` |
| Auto-compact: stateless history compacts at 80% of the context window + overflow recovery | on | `--auto-compact`, `/set auto_compact` |
| Function tools (strict): get_local_time, read_file, list_dir, calc | on | `/tool functions` |
| Model-created tools: `create_tool`, persisted in `~/.minx/tools/` | on (creation always prompts) | `--no-usertools`, `/tool rm <name>` |
| Custom tool: `run_python` (approval-gated) | on | `/tool python` |
| Web search + citations + sources | on | `--search-context`, `--allow-domain`, `--block-domain` |
| RSS news bangs: `!news` `!games` `!finance` -> `fetch_news` (curated feeds) | on | `/tool news` |
| Image gen (partials, edits, input images) -> `minx-out/` | on | `--image-*`, `/image`, `/attach` |
| Local shell (approval-gated, live output, `b` backgrounds the call, timeout_ms, max_output_length) | on | `/tool shell`, `/jobs`, `check_job` |
| apply_patch (V4A engine, approval-gated) | on | `/tool apply_patch` |
| Code interpreter (auto container, artifact download) | off | `--tool code_interpreter`, `--ci-memory` |
| File search (vector stores) | off | `/files add <path>`, `/files store <id>` |
| Remote MCP + approval flow | off | `--mcp 'label=url[;auth=T][;approve=never]'`, `/mcp` |
| Reasoning effort / verbosity / summaries | effort `medium`, verbosity `low`, summaries hidden | `--effort`, `--verbosity`, `--summary` |
| Cost + token accounting | per-turn line off; session totals on | `--stats`, `/stats`, `/usage`, `/tokens`, `/compact` |
| Memory: core digest (in instructions) + archive tools | mem0 backend (file fallback) | `--memory {off,file,mem0}`, `/memory`, `/remember` |
| Memory auto-extraction (mem0, post-turn, background) | on with mem0 | `--no-auto-memory` |
| JSONL wire log | off | `--log-json`, `/json on` |
| Auto-approve side effects | off | `-y` |

## Slash commands

`/help /exit /quit /new /model /effort /verbosity /summary /reasoning /state /system
/tools /tool /image /mcp /files /attach /memory /remember /set /jobs /tokens
/compact /stats /usage /id /json /save`

## Constraints

- `shell` + `code_interpreter`: rejected by the API in one request; minx auto-swaps.
- `temperature` / `top_p`: honored only at reasoning effort `none` (gpt-5.1+).
- file_search store creation needs the `vector_store.write` key scope.
- Web search: $10 / 1k calls. Containers: billed per 20 min session.
- Tool toggles change the prompt prefix: cache restarts next call.
- Excluded: `computer_use` (needs display driver), `tool_search` (gpt-5.4+).
- Memory lives in `~/.minx/` (`memory.md` digest+log; mem0 adds embedded
  Qdrant + SQLite). Design rationale: [docs/mem0plan.md](docs/mem0plan.md).
- The embedded Qdrant store is single-writer: one minx per memory dir. A
  second concurrent session falls back to file memory automatically.
