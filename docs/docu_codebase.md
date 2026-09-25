# The minx codebase

The onboarding document: what minx is, how a turn flows through the code,
the design rules that must survive any change, and the recipes for extending
it. Read this, then the module you're touching, and you can ship. The tool
canon is section 4; the memory design is section 5. References:
[docu_openai.md](docu_openai.md) (the OpenAI API) and
[docu_mem0.md](docu_mem0.md) (the mem0 library).

## 1. What minx is, and the decisions that shape it

minx is a chat harness driving the OpenAI Responses API (`gpt-6-luna`
default) with streaming, tools, and persistent memory, in a window by default
(GTK4 on Linux, SwiftUI on macOS) and in the terminal under `--cli`. It is
deliberately a direct `client.responses` consumer, not an Agents SDK app:
one model call plus app-owned logic is the whole loop, and the SDK's good
patterns (approval gates, error strings back to the model,
run-until-no-work) are mirrored, not imported.

Five decisions define the architecture; every module serves at least one:

1. **Prompt-cache stability is a correctness property.** Cached input costs
   10% of face value; a byte-unstable prefix is a silent ~10x cost
   regression that throws no error, and on gpt-5.6 and later the rewrite
   itself bills at 1.25x uncached input. Everything durable (instructions,
   tool definitions, include array) is assembled deterministically, in a fixed
   order, byte-identical across turns. Only two events may change the
   prefix mid-session, both deliberate: a tool toggle and a core-memory
   change.
2. **Stateless only.** Every request carries `store: false` and the full
   item history, reasoning items included (encrypted passback). Nothing
   retrievable is stored at OpenAI. One threading model, no switches.
3. **Memory is mem0+auto, ride or die.** One embedded-Qdrant store, always
   on, auto-extraction always on, no fallback. A store that cannot open
   fails startup like a bad API key. See docu_mem0.md for the full design.
4. **Local side effects are approval-gated; errors are values.** Anything
   touching the machine (shell, python, patches, MCP calls) passes a y/N
   gate in executors. Tool handlers never raise at the model; they return
   `"error: ..."` strings the model can react to. Failures are shown to the
   user as failures, never disguised as empty results.
5. **State advances only on completed responses; aborted turns are
   preserved, not erased.** A turn that dies mid-way (interrupt, stream
   error, overflow) keeps its context: pending items join history and every
   dangling tool call is answered with an interrupt stub, because a thread
   carrying an unanswered call is rejected by the API on the next request.

## 2. Module map

```
src/minx/
├── launch.py        the minx command: this platform's window, or the terminal REPL under --cli
├── macos.py         the macOS handoff: argv to the SwiftUI app, naming this install's interpreter
├── bridge.py        runs in a window's minx child: ui binding, gates, REPL input
├── cli.py           saved settings + argv -> Settings, startup checks, memory init, REPL loop
├── commands.py      /slash commands: session control without leaving the REPL
├── saved.py         settings.json: live changes saved, applied at start beneath the switches
├── settings.py      Settings dataclass, parameter vocabularies, price/window tables
├── ui.py            terminal rendering: colors, line-start tracking, approval prompts
├── core/
│   ├── engine.py        build_request + the send -> render -> execute turn loop
│   ├── conversation.py  StatelessState (history, commit/rollback) + SessionUsage
│   ├── events.py        streaming event dispatch, stall watchdog
│   ├── markdown.py      incremental markdown -> ANSI renderer (streaming-safe)
│   ├── toolkit.py       tools[] and include[] assembly (fixed order, stable bytes)
│   ├── stores.py        vector-store upload, container artifact download
│   └── content.py       attachments in, generated images out, path-safety helpers
├── tools/
│   ├── executors.py     dispatch of every local work item; the approval boundary
│   ├── builtin_tools.py simple function tools + run_python + dispatch table
│   ├── usertools.py     model-authored tools: create_tool, ast-loaded tool files
│   ├── apply_patch.py   V4A diff engine
│   ├── jobs.py          backgrounded shell jobs (detached, logged, reaped)
│   └── news.py          fetch_news over curated RSS feeds (the !news bangs)
├── memory/
│   ├── __init__.py      facade: lock, tool entry points, digest listener, retention
│   └── backends.py      Mem0Memory: tiered entries on embedded Qdrant
└── gtk/
    ├── app.py           the Adwaita application, actions, accelerators
    ├── window.py        session lifecycle, event routing, close and restart
    ├── backend.py       spawns the minx child, reads its events and stderr
    ├── chat.py          conversation rows and scroll-follow
    ├── composer.py      message box, input history, attachment chips
    ├── settings.py      the sidebar; every control runs one slash command
    ├── dialogs.py       memory, jobs, system prompt, stderr, save, shortcuts, about
    ├── widgets.py       shared labels, rows, code and terminal views
    ├── markdown.py      markdown blocks as widgets, incremental while streaming
    ├── markup.py        markdown to Pango markup and block signatures (pure)
    ├── termtext.py      command output filter: escapes, carriage returns (pure)
    ├── zoom.py          text zoom over GNOME's own text scaling
    └── layout.py        the sizes chosen for the window

macos/                   the SwiftUI window: a SwiftPM package with no dependencies
├── Sources/MinxKit/     pure: the protocol, the spawn, markdown blocks, the terminal filter, the commands
├── Sources/Minx/        the app: session and event routing, chat, composer, settings, dialogs
├── Sources/MinxIcon/    the app icon, drawn rather than shipped
├── Sources/MinxSelfTest/ the checks, as an executable (XCTest ships with Xcode, which minx does not need)
└── Fonts/               Raleway (OFL-1.1), bundled so the window reads the same on any Mac
```

The import graph is acyclic and has two poles. `settings.py` imports nothing
in-repo; `ui.py` imports only settings and is imported by everything else, so
all terminal output funnels through one module. `core/content.py` and
`tools/apply_patch.py` are pure leaves with no minx imports at all, and
`saved.py` imports settings alone.
`core/engine.py` is the hub: it reaches events, conversation, toolkit, stores,
executors and memory, and none of them reach back. `cli.py` and `commands.py`
sit above it and never import each other.

`launch.py` is the whole of the variant choice: `--cli` sends argv to
`cli.main`, anything else to this platform's window, and every variant parses
argv with the same `cli.parse_args`. On Linux the window is `gtk/app.py`, in
this same interpreter. On macOS it is a separate binary, so `macos.py` execs `Minx.app` from either
Applications folder, `/Applications` first since install.sh puts it there, with `MINX_PYTHON` naming the
interpreter it must run minx with (a Dock launch has no shell to inherit one
from, and falls back to what install.sh recorded in the app's defaults).
`MINX_APP` names the app outright; `MINX_APP_DIR` tells install.sh where to put
it.

Either window then runs minx in a child process and speaks one protocol to it:
`bridge.py` rebinds `ui`'s output and gate functions to JSON lines on a pipe and
hands `cli` an `input()` that reads GUI lines, so startup, argv parsing, command
dispatch, exit codes and Ctrl+C all stay in minx and no window is a second
implementation of the harness. The protocol rides two pipes of its own, never
stdin or stdout, because a shell command minx runs inherits those. `gtk/` and
`macos/` import the harness; nothing in the harness imports either. The price is
that the bridge reaches into internals (`cli._init_readline`,
`commands._COMMANDS`, `executors._run_live`, `engine.build_request`,
`events.render_stream`); `tests/test_bridge.py` pins every one of them.

`~/.minx/` holds everything durable: the Qdrant store and SQLite history
(memory), `tools/` (user tools), `history` (readline), `settings.json` (the
saved settings, owner-only since MCP bearer tokens ride it), and `output/`, whose
`<yyyymmdd>` folder for the session's start day receives images, downloads,
job logs, JSONL wire logs, and replies saved with `/save`. That folder is also
the working directory of every subprocess minx starts (shell commands,
background jobs, `run_python`, user tools) and the root that relative paths
resolve against in `read_file`, `list_dir`, and `apply_patch`, so anything a
script writes or downloads lands there; `build_request` names the path in the
instructions so the model knows it. `builtin_tools.configure(out_dir)` at
startup copies the path for the handlers that never see `Settings`. Startup
symlinks `~/Offline/MINX` to the output root. `--memory-dir` moves the lot;
`--out-dir` overrides the day folder alone.

## 3. The life of a turn

`cli._repl_loop` reads a line. Slash lines go to `commands.handle`;
everything else becomes a user message item and enters
`engine.run_turn(repl, pending)`:

1. **Build.** `build_request` composes instructions (base + memory rules +
   `# Memory digest` block when loaded) and pulls `tools[]`/`include[]`
   from `toolkit`. Stable order, stable bytes; `store: false` from the
   state; `stream: True` always.
2. **Send and render.** `client.responses.create(**request)` streams;
   `events.render_stream` dispatches semantic events: text deltas through
   the `markdown` renderer, reasoning summaries dim (when enabled), tool
   progress as status lines, images to disk mid-stream, citations
   collected. The final Response object arrives on the terminal event. A
   stall watchdog prints one dry line per silence gap.
3. **Commit.** Only `status == "completed"` commits: the sent items plus
   every output item (reasoning included) append to
   `StatelessState.history`. Anything else returns without advancing.
4. **Execute.** `executors.collect_work` filters the output for local work
   (`function_call`, `custom_tool_call`, `shell_call`, `apply_patch_call`,
   `mcp_approval_request`); `execute_all` runs each behind its gate and
   produces the `*_output` input items. Loop back to step 1 with those as
   `pending` until a response carries no work.
5. **Settle.** On the clean exit: post-turn memory extraction fires in the
   background (`memory.auto_add`), ephemeral tool outputs (fetch_news) are
   stubbed out of history, the transcript records the reply.
6. **Recover.** `finally`: an aborted turn is preserved: uncommitted
   pending items (the user message or executed tool outputs) join history
   and `executors.interrupted_outputs` answers any dangling calls, so the
   model keeps the context next turn. A context overflow before anything
   committed compacts (`responses.compact`) and retries once; mid-turn
   overflow preserves the turn and arms a forced compaction between turns
   (`maybe_auto_compact`, also triggered at 80% of the window).

Ctrl+C mid-stream closes the SSE connection and abandons the turn; Ctrl+C
mid-shell kills only that command and reports the interrupt to the model.

## 4. Tools: the canon

The rule this section exists to enforce: **everything a tool is and does
lives in the tool's own home** (its definition, its handler, its flags),
and the shared machinery only *references* tools, never redefines them. A
tool split across modules is the deviation. minx has no decorator
framework, so the colocated unit is a module (or file) exporting its
definition dict plus its `run`, mirroring the Agents SDK's `FunctionTool`.

### Primary sources

Read these before changing tool wiring; do not work from memory.

| Source | What it settles |
|---|---|
| [Agents SDK, Tools](https://openai.github.io/openai-agents-python/ref/tool/) | `FunctionTool` colocates name, description, schema, handler, strictness on one unit. |
| [Agents SDK, function_schema](https://openai.github.io/openai-agents-python/ref/function_schema/) | Name from the function, description from its docstring, params from its signature: one source. |
| [Responses API, function calling](https://developers.openai.com/api/docs/guides/function-calling) | Wire shape: `type`, `name`, `description`, `parameters`, `strict`. |
| [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) | Strict mode: `additionalProperties: false`, every property required, optionals as nullable types. |
| [Citation formatting](https://developers.openai.com/api/docs/guides/citation-formatting) | Inline citation delimiters (U+E200/U+E202/U+E201) the renderer strips. |
| [docu_openai.md](docu_openai.md) | The Responses API parameter surface and the prompt-cache rules the tools array must honor. |

### The shapes a tool takes here

1. **Self-contained module tool** (`tools/news.py`, every generated user
   tool file): `TOOL` (definition), `run(args)`, optional flags
   (`EPHEMERAL`). The reference shape; registries import `news.TOOL` and
   `news.run`, nothing about the tool appears elsewhere.
2. **Simple builtin** (`builtin_tools.py`: `get_local_time`, `read_file`,
   `list_dir`, `check_job`, `calc`): trivial implementations whose home is
   the shared module; definition in `FUNCTION_DEFINITIONS`, handler beside
   it.
3. **Subsystem tool** (`memory/__init__.py`: `search_memory`,
   `save_memory`): the implementation is a package, so the package owns
   `TOOL_DEFINITIONS` and `HANDLERS` beside `tool_search`/`tool_save`;
   `builtin_tools` merges the handlers, `toolkit` appends the definitions.
4. **Custom (freeform) tool** (`run_python`): type `custom`, input is raw
   text, dispatched by item type and approval-gated in executors.
5. **API-native / hosted tool** (`web_search`, `image_generation`, `shell`,
   `apply_patch`, `code_interpreter`, `file_search`, `mcp`,
   `programmatic_tool_calling`): no local handler; either the API runs it or
   it arrives as its own item type that executors answers.
   `toolkit.build_tools` shapes their definitions from Settings.
   `programmatic_tool_calling` is the odd one: it runs nothing itself, and
   instead marks the other groups `allowed_callers: ["direct",
   "programmatic"]` so the hosted runtime may drive them. Its own `program`
   items are never local work.

### Registration and dispatch (machinery that only references)

- `toolkit.build_tools(settings)` assembles the wire array one group at a
  time in the fixed `settings.TOOL_KEYS` order, pulling definitions from
  each tool's home. Memory's two tools are appended unconditionally
  (memory is not a toggleable group). Never hand-write a schema here.
- `builtin_tools._HANDLERS` is the function-call dispatch table: builtins,
  then `memory.HANDLERS`, then module tools. `call_function(name,
  arguments)` parses the JSON once and dispatches.
- `builtin_tools.EPHEMERAL_TOOLS` is derived from module-tool flags, never
  hand-listed.
- `usertools` owns everything model-authored and exposes
  `handles(name)`/`dispatch(name, arguments)` so executors routes without
  naming tools.
- `executors._execute` is the top of dispatch, keyed on response item
  type. `engine.run_turn` collects ephemeral call ids and evicts their
  bulky outputs from history once answered.

No module outside a tool's home may hardcode that tool's name to change its
behavior. Presentation-only touches stay in `executors` and are the one
tolerated exception: friendlier status labels, memory hit counts, and the
failure-vs-empty display distinction.

### Invariants a new tool must respect

- **Strict schema**: `strict: True`, `additionalProperties: false`, every
  property in `required`, optionals as nullable types (`["string",
  "null"]`), never by omission.
- **Prompt-cache stability**: the tools array must be byte-identical across
  a session and follow `TOOL_KEYS` order. Definitions are literals, built
  deterministically.
- **Errors are values**: handlers return `"error: ..."` strings;
  `call_function` wraps unexpected exceptions into the same shape.
- **Side effects are approval-gated** through `ui.confirm` /
  `confirm_shell` in executors. `--yes` answers the y/N gates; `create_tool`
  is not among them, since reviewing model-authored code is the security
  boundary. `--auto`, or `/auto` mid-session, answers every gate there is:
  `background` at the shell (the narrower choice, so it outranks `--yes`
  there), yes everywhere else, tool creation included. Each gate reads
  `settings.yes or settings.auto` and `yes` holds `--yes` alone, so `/auto
  off` leaves the gates as `--yes` set them; `usertools.set_auto` carries the
  flag to `create_tool`, which never sees `Settings`.
- **Ephemeral output**: bulk the model reads once and summarizes sets
  `EPHEMERAL = True` so history is not flooded.
- **Files land in the output folder**: a subprocess runs with
  `cwd=settings.out_dir` (`builtin_tools.workdir()` where no `Settings` is at
  hand) and a relative path goes through `builtin_tools.resolve_path`. A tool
  that writes or downloads does it there; nothing invents another location.
- **The caller round-trip**: a call the hosted programmatic runtime produced
  carries `caller = {type: program, caller_id}`, and its output must echo that
  back unchanged or the program never resumes. `executors._with_caller` does it
  for all four call types that carry one (`function_call`, `custom_tool_call`,
  `shell_call`, `apply_patch_call`), and `_stub_caller` for every interrupt
  stub, keyed on the field being present, so a direct call is untouched.
  `mcp_approval_request` carries no caller and its response needs none.
  Anything that builds a `*_output` item by hand has to preserve it.

### Adding a function tool (checklist)

1. Put the definition and `run(args) -> str` in the tool's home (shapes
   1-3 above).
2. Register the handler: single-tool modules go in
   `builtin_tools._MODULE_TOOLS`; a subsystem exposes a `HANDLERS` map that
   `builtin_tools` merges.
3. Append its definition in `toolkit.build_tools`, in `TOOL_KEYS` order;
   toggleable groups add a key to `TOOL_KEYS`/`DEFAULT_ENABLED` in
   settings.py.
4. Set `EPHEMERAL = True` only for bulk-read-once output.
5. Test: schema strictness, handler round-trip, toolkit gating.

### The tool builder (`create_tool`)

The model can author new shape-1 tools at runtime. `usertools` validates
the name (`[a-z][a-z0-9_]*` up to `API_FUNCTION_NAME_MAX`, 128 characters,
or fewer where the filesystem's `NAME_MAX` is tighter; no builtin
collision), `_strictify`s the
schema (closed objects, all-required, recursing structurally so a property
literally named "properties" is not mistaken for a keyword, and refusing what
it cannot close rather than shipping it), parses the
code with `ast` requiring a module-level `run` (never executing at load),
prompts unless auto stands in, persists to `~/.minx/tools/<name>.py`,
and registers.
Calling a user tool runs the file in a fresh subprocess with the arguments
as JSON on stdin; spawn failures and non-zero exits come back as error
strings that tell the model to fix and resubmit. There is no execution
deadline: the tool runs to completion, and Ctrl+C ends it.

## 5. Memory

One mem0 store, always on. Embedded Qdrant under `~/.minx/qdrant`,
extraction LLM `gpt-6-luna` at `reasoning_effort: high`
(`is_reasoning_model: True` is required twice over: mem0's name heuristic
matches only o1/o3/gpt-5 and misses this model, and mem0 forwards
`reasoning_effort` on that branch alone, so dropping the flag would send
temperature and silently lose the effort), embedder
`text-embedding-3-small`, SQLite history at `~/.minx/mem0-history.db`,
`user_id` from `--memory-user` or the OS user. A store that cannot open (a
second minx on the same dir) fails startup with a typed error. Owner:
`minx/memory/`: the facade (`__init__.py`) holds the lock, the tool entry
points, the digest listener, and retention; the backend (`backends.py`)
holds tiers, supersession, and formatting. Library analysis:
[docu_mem0.md](docu_mem0.md).

**Tiers.** Every entry carries `metadata.tier`:

| Tier | Written by | Meaning | Rendered as |
|---|---|---|---|
| `core` | `save_memory(core=true)`, `/memory core` | durable personal fact; always in the prompt via the digest | `[stamp · core]` |
| `saved` | `save_memory(core=false)`, `/memory add`, `/remember` | explicit archive fact | `[stamp · saved]` |
| `auto` | post-turn extraction | machine-inferred, unverified | `[stamp · auto]` |

Untagged entries render with no marker.

**The digest.** `digest()` = all core-tier entries, oldest first, as `-`
bullets, appended to the instructions under `# Memory digest`. Loaded once
at startup into `settings.memory_digest`; a listener (registered in cli.py,
fired by the facade after every save and forget) pushes the recomputed
digest so a core change lands in the very next request. Cost: one
prompt-cache miss per core change; identical recomputes keep identical
bytes and the cache.

**Supersession.** `save_memory(content, core, replaces)`: a non-null
`replaces` adds the fact, then deletes every entry containing that needle,
across all tiers, under the same lock, and reports the count. Add-then-delete
is the atomicity guarantee: mem0 has no transaction, so a failure between the
two steps leaves the old fact standing rather than a hole. mem0 is ADD-only
and consolidates nothing, so this is the only mechanism keeping a corrected
fact from coexisting with its contradiction. Blank needles delete nothing.
Human-side deletion is `/memory forget <id:prefix|text>` (ids never match
text and vice versa).

**Honest failures.** `tool_search` retries once (the query embedding rides
a network call), then returns an `error:` string; executors render it as
"memory search failed", visually distinct from "0 hit(s)". An empty query
lists every entry, newest first, bounded only by the caller's own
`max_results`: enumeration the model otherwise has no way to get.

**Retention, two speeds.** Explicit saves store verbatim (`infer=False`);
after each completed turn with user text and a reply, a fire-and-forget
daemon thread hands the turn to `add(infer=True)` tagged `auto`, bounded by
`_EXTRACTION_RULES` (user-stated durable facts only; assistant statements,
meta-chatter, and inference excluded). Extraction sees existing memories
and hash-dedups, so known facts are not re-extracted. It never blocks the
REPL and never touches the request path.

**Locking and lifecycle.** A module lock serializes all backend access
(embedded Qdrant is not thread-safe against the retention thread). Both the
acquire and the exit-time flush wait without a deadline: a guessed span
cannot tell a slow write from a wedged one, so what bounds them is the HTTP
call underneath and, failing that, Ctrl+C, which raises through a blocking
acquire and a join alike (the retention threads are daemons and die with the
process). Exit then closes SQLite and both Qdrant clients explicitly.
`get_all` pages at the collection's own live point count, so a listing is
complete rather than capped.

**Steering.** The instruction block in `engine.build_request` directs the
model: search before asking for a personal fact AND whenever a message
references a person, title, work, topic, or preference it might have
context on; save durable facts the same turn; the core criterion (name,
age, pronouns, home location and timezone, languages, profession, hard
constraints, and standing tastes the user states about themselves, so a
plain "I love X" lands core, not `auto`); replaces-on-change; distrust of
`auto`. The save_memory tool description repeats the criterion so it
survives instruction overrides via `--system`.

**Why this shape.**

- Tool-based recall, not per-turn injection (mem0's canonical pattern):
  injection bypasses the tool architecture, the raw user message is a bad
  query ("and in Paris?" retrieves garbage) while the model formulates good
  ones mid-conversation, and injected snippets tax every turn and fossilize
  into replayed history. Recall here costs one round-trip only when the
  model wants it (~$0.001 on a warm cache).
- Digest in instructions: for one user the durable fact set is bytes, and
  full context is the accuracy baseline that beats every retrieval system
  (docu_mem0.md section 2). The hot set rides every prompt; only the long
  tail is searched.
- One store: a split store means several writers and no reconciler, with an
  always-loaded copy nobody curates; one store with tiers makes
  supersession a single operation and leaves no second copy to drift.
- Ride or die: an optional memory that silently degrades lets a session run
  blind while the facts sit in the store; a hard startup failure is
  diagnosable, a silent fallback is not.
- Not used, and why: OpenAI vector stores as the archive (the key lacks
  `vector_store.write`, and $2.50/1k searches buys nothing a local store
  doesn't); mem0's hosted platform and MCP (SaaS; the platform exclusives
  don't matter for a single-user CLI, and its `add` is queue-async);
  session resume as a memory substitute (conversation state, not facts).

## 6. Rendering and terminal discipline

All output funnels through `ui._raw`/`_line`, which track whether the
cursor sits at column 0 so status lines never tear a streamed paragraph; a
re-entrant lock keeps background threads (retention, stall watchdog, job
reaper) from interleaving mid-line. Untrusted text (model output, tool
results, web titles) is stripped of control bytes before it reaches the
terminal: C0 apart from tab and newline, DEL, the whole C1 block (a terminal
that decodes C1 from UTF-8 reads U+009B as CSI, which would erase the line
under review), and the bidi reordering controls. Invisible joiners stay, since
stripping them would break emoji sequences and they cannot move the cursor.
The live shell tee stays raw deliberately, since the user approved that
program's output. `markdown.MarkdownStream` renders streamed
markdown incrementally (bold/italic/code/links-as-labels/headers by level/
bullets/ordered items/quotes/fences/tables, hanging-indent word wrap, OpenAI
citation-token stripping) with one hard invariant: **output is
chunk-invariant**, the same text renders identically however the deltas split
it. Emphasis has two spellings and they never cross: only the delimiter that
opened a span may close it. `_` is read under stricter rules than `*`, since
identifiers carry underscores and losing one renames the thing in front of the
user: a lone `_` opens only where CommonMark's flanking rules allow AND the
rest of the line already holds a closer; an underscore still inside the
opener's own word settles it as a name outright, so `_leading_underscore` keeps
its marker whatever follows on the line; and a run of two or more (`__init__`)
is never a marker at all. That closer lookahead is the one place the renderer
may hold a whole line.
A marker is markup and never reaches the terminal: a fence's backticks and
info string are consumed like an inline span's, and the block renders under a
dim `│` gutter at the opener's indent, verbatim and unwrapped. A table is
fitted rather than wrapped whole: its widest columns shrink until the row fits
the terminal, cells wrap inside the column they were given, and a row stands as
tall as its tallest cell. Approval prompts
(`confirm`, `confirm_shell`) display the exact bytes under review.

## 7. Settings, pricing, limits

`Settings` is one dataclass holding everything that shapes a request plus
CLI behavior; `cli.build_settings` is the single argv translation point,
`/set` and `/tool` mutate it live (with validation that leaves settings
untouched on bad input). Price and context-window tables carry a
`MODEL_DATA_VERIFIED` date and degrade gracefully for unknown models
(cost estimation off, auto-compact disarmed, both announced). The
shell/code_interpreter API rivalry is enforced in one place
(`Settings.enable_tool`). Every numeric limit lives in a named constant at
its owner's top and states its value in the message shown when it fires;
the README's Limits table is the index.

Settings persist through `saved.py`, in three layers at startup: the
dataclass defaults, then `Saved.load` applying `<memory-dir>/settings.json`
(each entry checked, a bad one skipped with a warning), then
`build_settings` laying argv over both. `Saved.track` snapshots that result,
and `commands.handle` calls `Saved.sync` after every command, which writes only
what changed since the last snapshot and drops any key whose value is back at
its default. That diff is what keeps switches out of the file. It works on flat
keys (one per scalar, `tool.<group>`, `mcp.<label>`, `vector_store.<id>`), so a
live change to a list never saves the entries a switch added. The file is
replaced whole through an owner-only temp file. `/set reset` is
`saved.restore_defaults` plus an emptied file, and both sidebars end in a
Reset All Settings row that runs it after a confirmation. Neither touches
memory, user tools or the thread.

## 8. Testing

`pytest tests/ -q`: offline, fast (~5s), no network, no API key. The mem0
pipeline itself is exercised live (it needs network); its logic is tested
against a faked mem0 client (`test_mem0_backend.py`), the facade against a
fake backend (`test_memory_facade.py`). Conventions the suite enforces and
any change must keep:

- **Cache stability** (`test_cache_stability.py`): request prefix bytes
  identical across turns, tools in TOOL_KEYS order, rivals never coexist.
- **Exit paths** (`test_run_turn.py`, `test_autocompact.py`): every way a
  turn dies leaves history free of unanswered tool calls (interrupt stubs
  answer them) while keeping the turn's context; overflow recovery
  compacts-and-retries pre-commit, preserves-and-arms mid-turn.
- **Security boundaries** (`test_executors.py`, `test_content.py`,
  `test_stores.py`, `test_ui.py`): decline paths, hostile
  filenames/stems never escape their directories, control bytes never
  reach the terminal, capture caps hold.
- **Renderer chunk-invariance** (`test_markdown.py`): every feature is
  tested split across arbitrary delta boundaries; tables fit the width and
  hold their styles across a cell wrap; the apply_patch engine has
  generative fuzz round-trips.
- **Memory honesty** (`test_memory_facade.py`, executors tests): errors
  never render as zero hits, the digest listener fires on save/forget and
  never on search, busy locks report instead of freezing, replaces
  deletes across tiers.
- **Startup and the loop** (`test_startup.py`): the eager failures keep their
  exit codes and their order, both exit paths flush retention, and nothing
  typed at the prompt (a bad command, a dying turn, Ctrl+C) ends the session.
- **The wire log** (`test_wire_log.py`): an MCP bearer token is redacted from
  the log and never from the live request, and the file is owner-only.
- **Saved settings** (`test_saved.py`, `test_startup.py`): switches never
  reach the file, a default leaves it, bad entries warn and are dropped at the
  next save, the file is owner-only, argv outranks it at startup, and `/auto`
  and `/set reset` reach `create_tool`'s gate too.
- **The windows** (`test_bridge.py`, `test_backend.py`, `test_widgets.py`,
  `test_zoom.py`, `test_markup.py`, `test_termtext.py`, `test_launch.py`,
  `test_macos.py`): the bridge's rebinding of minx internals and its protocol,
  the spawn and its failure modes, the widgets on a real display, and which
  variant a given argv and platform picks. The display-bound files skip where
  there is none.

Known gaps, so nobody reads the suite as wider than it is: `Mem0Memory.__init__`
and `close()` are uncovered, because the tests build the backend through
`object.__new__` to stay off the network, so the mem0 wiring itself (the config
dict, the env vars set before the import, the warmup search, and the client
shutdown) is only ever exercised live.

Also run `.venv/bin/python -m ruff check src tests` and
`.venv/bin/python -m mypy src/minx`; both are clean and must stay so. mypy
skips `src/minx/gtk`: gi ships no stubs, so every widget is `Any` and what is
left to check is our annotations against untyped objects.

The macOS window carries its own checks, since none of it is Python:
`swift run minx-selftest .venv/bin/python` covers the protocol, the markdown
blocks, the terminal filter and the command quoting, then boots the real bridge
through the real spawn and reads its hello, the way `test_backend.py` does on
Linux. install.sh runs it before assembling the app. It is an executable rather
than an XCTest bundle because XCTest ships with Xcode, and the Command Line
Tools are all minx asks for.

## 9. Recipes

- **New function tool**: section 4 checklist.
- **New slash command**: handler in commands.py (`def _name(repl, arg)`),
  entry in `_COMMANDS`, line in `HELP`, validation that warns and leaves
  state untouched, test in test_commands.py. `/save` is the model for a
  command that makes its own API call: a strict `json_schema` format so the
  answer is never prose, usage added to `SessionUsage`, and a fallback that
  warns and still delivers when the call fails. A command that changes a
  setting is saved without more work, since `handle` syncs after every
  command; the setting itself needs a key in saved.py or it is not saved.
- **New CLI flag**: parse_args + build_settings in cli.py, field in
  Settings, test in test_cli.py. If it changes the request shape, prove
  byte-stability in test_cache_stability.py. If it also gets a slash command,
  give it a key in saved.py's `_SCALARS` with the check its value must pass.
- **Touching memory**: read section 5 first (docu_mem0.md for the library
  itself). Any new store operation
  goes through the facade (lock, error stringification, digest refresh);
  any change to what the model should do with memory updates BOTH the
  engine instruction block and the tool descriptions.
- **Touching the request shape**: build_request assembles in a stable
  order; anything conditional must be conditional on session-stable
  settings, or it breaks the cache silently.
- **New streamed event**: events.py dispatch, ignore-unknown stays the
  default for forward compatibility.

## 10. Sharp edges worth knowing before they cut you

- The embedded Qdrant store is single-writer: two minx processes on one
  `~/.minx` cannot coexist; the second fails at startup by design.
- `model_dump()` on fresh SDK output items warns on union variants newer
  than the SDK; every dump site passes `warnings=False`.
- The SDK streams over `httpx2`, and its exception tree is unrelated to
  `httpx`'s. `engine` catches `httpx2.HTTPError` because stream iteration
  raises the transport's own error rather than `APIConnectionError`, and
  `test_run_turn` pins that family: a test built on the legacy one passes
  against a handler that catches nothing.
- shell and code_interpreter are mutually exclusive per request (API 400,
  undocumented); `enable_tool` displaces the rival.
- `max_output_length` on shell calls is a combined stdout+stderr character
  budget per command, not one pool the call's commands share, echoed back in
  the output item.
- readline is libedit on stock macOS: Ctrl+R needs the em-inc-search-prev
  binding, and prompt escapes must be wrapped in \001/\002.
- A one-shot `--prompt` run still flushes memory retention before exit; Ctrl+C
  mid-flush abandons the write there and then.
- `/tool <name>` with no argument toggles the group, while a bare
  `--tool <name>` on argv always turns it on; argv also swallows the
  displaced-rival warning the REPL prints.
- `StreamContext` is rebuilt per API call, not per turn, so a turn that runs
  several tool rounds prints its source list once per round.
- The bridge rebinds harness internals by name, so renaming `_run_live`,
  `_init_readline` or a `_COMMANDS` key breaks both windows while every harness
  test still passes; `test_bridge.py` is the tripwire.
- The GTK window needs the venv to see the system PyGObject, so on Linux it is
  built with `--system-site-packages`; a venv without it makes `import gi` fail
  and the installer rebuilds it. The macOS venv needs none of that.
- SwiftUI's `@State` is a macro in the current SDK and its plugin ships only
  with Xcode, so the window holds view state in `@StateObject` over the small
  `Local` box instead; everything else builds with the Command Line Tools.
- The macOS app takes an exclusive lock on
  `~/Library/Application Support/minx/instance.lock`, so a second launch raises
  the first window rather than failing later on the single-writer memory store.
- Only `commands.handle` saves settings. A change made anywhere else (a turn,
  the digest listener) lasts for the session alone, which is what keeps the
  memory digest out of the file.
- Saving is a diff against the post-argv snapshot, so it records changes, not
  intent. `/mcp add` under a launch whose `--mcp` already turned the `mcp`
  group on changes nothing about the group, and the next plain start lists the
  saved server with the group off. `/files store` under `--vector-store` does
  the same to the `file_search` group.

## 11. API coverage

Which OpenAI capabilities minx wires; the API itself is documented in
[docu_openai.md](docu_openai.md).

| Capability | Status | Where |
|---|---|---|
| Responses create + streaming | wired | engine.py, events.py |
| Prompt caching (key, retention, stats) | wired | settings.py, engine.py, ui.py |
| Explicit cache breakpoints (`prompt_cache_options`) | not wired; the gpt-5.6 defaults, one implicit breakpoint and a 30m floor, are what an append-only history wants | docu_openai.md section 5 |
| Stateless threading (store=false, encrypted reasoning passback) | wired, sole mode | conversation.py |
| Reasoning effort/summary/context, verbosity | wired | `--effort`, `/effort`, `/set` |
| Function calling (strict) | wired | builtin_tools.py, memory/, executors.py |
| Custom tool (freeform) | wired | run_python |
| Web search + citations + sources | wired | toolkit.py, events.py, ui.py |
| Image generation + edits + input images | wired; the final image is saved from the done item. Partial frames are not: minx never sends `partial_images`, and the one frame the API emits anyway is ignored | toolkit.py, events.py, content.py |
| Local shell contract | wired | executors.py |
| apply_patch (V4A) | wired | apply_patch.py, executors.py |
| Code interpreter + artifact download | wired, off by default | toolkit.py, stores.py |
| File search + vector stores | wired, off by default | stores.py, `/files` |
| Remote MCP + approvals | wired, off by default | toolkit.py, executors.py, `/mcp` |
| Programmatic tool calling (hosted JS runtime driving our tools) | wired, off by default | toolkit.py, executors.py, `/tool programmatic_tool_calling` |
| Fast mode / scale / ultrafast service tiers | wired; `scale` (rejected on gpt-5.6 and later) and `ultrafast` (access-controlled, sol only) warn as narrow values | `--service-tier`, `/set service_tier` |
| Multi-agent orchestration (beta) | not wired | docu_openai.md section 3 |
| input_tokens.count | wired | `/tokens` |
| responses.compact | wired | `/compact`, auto-compact |
| Server-side compaction (`context_management`) | not wired, and not wanted under `store: false`: it would compact the input server-side while the local history stayed uncompacted, so the next turn would resend the full thread anyway. `responses.compact` hands the compacted items back, which is what a client owning its own history needs | engine.py |
| Chain / conversation state | not wired | docu_openai.md section 4 |
| `truncation`, `metadata` | not wired: truncation drops items off the front of a thread minx owns and compacts itself, and metadata is inert under `store: false` | engine.py |
| `stream_options.include_obfuscation` | not wired: setting it false trades a side-channel mitigation for bandwidth, which a local CLI does not need | engine.py |
| Structured outputs (parse) | not wired | docu_openai.md section 8 |
| Background mode, WebSocket, prompt templates | not wired | docu_openai.md section 3 |
| Computer use, tool_search, skills | not wired | docu_openai.md sections 7.10, 7.11, 7.13 |
| Images/Audio/Realtime/Sora/Evals/Admin APIs | not wired | docu_openai.md section 10 |
