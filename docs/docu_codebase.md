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
run-until-no-work, `reset_tool_choice`) are mirrored, not imported.

Five decisions define the architecture; every module serves at least one:

1. **Prompt-cache stability is a correctness property.** Cached input costs
   10% of face value (5% on gpt-6.1 and gpt-6.2); a byte-unstable prefix is
   a silent ~10x cost regression that throws no error, and on gpt-5.6 and
   later the rewrite itself bills at 1.25x uncached input. Everything
   durable (instructions, tool definitions, include array) is assembled
   deterministically, in a fixed order, byte-identical across turns. The
   prefix changes mid-session only on a deliberate event: a command that
   changes the instructions or the tools (a tool toggle, `/system`,
   `/image`, `/mcp`, `/files`, `/set web_context`) or a setting the API keys
   its cache on (`/model`, `/effort`, `/verbosity`, `/set parallel`,
   `/set service_tier`; docu_openai.md section 5), a newly registered user
   tool, a core-memory change, a compaction, or the eviction of an ephemeral
   output when a turn finishes cleanly. From gpt-6.2 on, the
   API renders top-level `instructions` after the input and bills them
   uncached on every request; minx keeps them there, so a core-memory change
   or `/system` never edits the history, which on gpt-6.2 would also drop
   every reasoning item after the edit. An edit inside the history still
   does: evicting an ephemeral output drops the reasoning that followed it.
2. **Stateless only.** Every request carries `store: false` and stands on the
   full item history, reasoning items included (encrypted passback). HTTP sends
   all of it; the open connection sends what the API does not hold on it yet.
   No response is kept at OpenAI for minx to fetch later. One threading model,
   no switches.
3. **Memory is mem0+auto, ride or die.** One embedded-Qdrant store, always
   on, auto-extraction always on, no fallback. A store that cannot open, or
   opens without its lemmas, entity links or keyword search, fails startup
   like a bad API key. See section 5.
4. **Local side effects are approval-gated; errors are values.** Anything
   that acts on the machine or beyond it (shell, python, patches, MCP calls,
   a new tool's code) and any read outside the output folder passes a gate in
   executors. A tool approved once runs unasked after, and memory writes do
   not ask, by decision; the README states that trust model. Tool handlers
   never raise at the model; they return
   `"error: ..."` strings the model can react to. Failures are shown to the
   user as failures, never disguised as empty results.
5. **State advances only on completed responses; aborted turns are
   preserved, not erased.** A turn that dies mid-way (interrupt, stream
   error, overflow) keeps its context: pending items join history, the
   outputs of calls that finished stay, and every dangling tool call is
   answered with an interrupt stub, because a thread carrying an unanswered
   call is rejected by the API on the next request.

## 2. Module map

```
src/minx/
├── launch.py        the minx command: this platform's window, the terminal REPL under --cli, a program's bridge under --bridge
├── macos.py         the macOS handoff: argv to the SwiftUI app, naming this install's interpreter
├── bridge.py        runs in a window's minx child and under --bridge: ui binding, gates, REPL input, queries, client tool calls, interrupts
├── cli.py           the memory-dir lock, saved settings + argv -> Settings, startup checks, memory init, REPL loop
├── commands.py      /slash commands: session control without leaving the REPL
├── saved.py         settings.json: live changes saved, applied at start beneath the switches
├── settings.py      Settings dataclass, parameter vocabularies, price/window tables, the turn cost
├── controls.py      the control characters and the escape filter for untrusted text and command output, shared by ui, executors and the GTK window
├── ui.py            terminal rendering: colors, line-start tracking, approval prompts, control reveal
├── core/
│   ├── engine.py        instructions, build_request, and the send -> render -> execute turn loop
│   ├── connection.py    the open connection to the Responses API, with HTTP for what it does not serve
│   ├── conversation.py  StatelessState (history, commit, eviction) + SessionUsage
│   ├── events.py        streaming event dispatch, stall watchdog
│   ├── markdown.py      incremental markdown -> ANSI renderer (streaming-safe)
│   ├── toolkit.py       tools[] and include[] assembly (fixed order, stable bytes), the family each call comes from
│   ├── stores.py        vector-store upload, container artifact download
│   └── content.py       text a request can carry, attachments in, generated images out, safe names, exclusive and atomic writes
├── tools/
│   ├── executors.py     dispatch of every local work item; the approval boundary
│   ├── builtin_tools.py simple function tools, run_python, the isolated Python child, approvals, the dispatch table
│   ├── arith.py         calc's evaluator, a leaf the calc child runs as its script
│   ├── usertools.py     model-authored tools: create_tool, ast-loaded tool files, the strict-form check
│   ├── clienttools.py   tools a --bridge client declares and answers: checks, flags, outputs
│   ├── apply_patch.py   V4A diff engine
│   ├── jobs.py          backgrounded shell jobs (detached, logged, reaped) and check_job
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
    ├── settings.py      the sidebar; every control that changes minx runs one slash command
    ├── dialogs.py       memory, jobs, system prompt, stderr, save, shortcuts, about
    ├── widgets.py       shared labels, rows, code and terminal views
    ├── markdown.py      markdown blocks as widgets, grown in place while streaming
    ├── markup.py        markdown parsing (incremental), Pango markup, block signatures (pure)
    ├── memorylines.py   memory listing and search lines split into id, stamp and text (pure)
    ├── termtext.py      command output in a text view: a carriage return rewriting the line (pure)
    ├── zoom.py          text zoom over GNOME's own text scaling
    └── layout.py        the sizes chosen for the window

macos/                   the SwiftUI window: a SwiftPM package with no dependencies
├── Sources/MinxKit/     no UI: the protocol, the minx process, the transcript its events grow, markdown blocks, the terminal filter, the commands, the walk through past input, the toast a chain of quiet commands shares
├── Sources/Minx/        the app: session and event routing, chat, composer, settings, dialogs
├── Sources/MinxIcon/    the app icon, drawn rather than shipped
├── Sources/MinxSelfTest/ the checks, as an executable (XCTest ships with Xcode, which minx does not need)
└── Fonts/               Raleway (OFL-1.1), bundled so the window reads the same on any Mac
```

The import graph is acyclic and has two poles. `settings.py` imports nothing
in-repo; `ui.py` imports only settings and controls and is imported by nearly
everything else, so all terminal output funnels through one module.
`controls.py`, `core/content.py`, `tools/apply_patch.py`, `tools/arith.py`,
`tools/news.py` and `memory/backends.py` are leaves with no minx imports at
all, and `saved.py`
imports settings and `core/content.py` alone. Images, downloads, saved replies
and transcripts, job logs and the wire log each take a name nothing holds yet,
through `content.claim` (the first free numbered name, taken in one exclusive
open) or `content.created` (the same, removed again if the write fails); a
patch, a user tool and `settings.json` are written whole in their place, through
`content.write_atomic`. `core/engine.py` is the hub: it reaches events,
connection, conversation, toolkit, stores, executors, memory, usertools and
clienttools, and none of them reach back. `tools/clienttools.py` sits above usertools,
whose strict-form check and built-in names it reuses; usertools learns the
names the client holds from `cli`, at `configure`, so the two never import
each other both ways. `commands.py` sits above the engine, `cli.py` above both, and
`bridge.py` above `cli`.

`launch.py` is the whole of the variant choice: `--bridge` sends argv to
`bridge.serve`, checked first since stdout is the protocol from there on,
`--cli` to `cli.main`, anything else to this platform's window, and every variant parses
argv with the same `cli.parse_args`, which also answers `-h`, `--help` and
`--version`: `launch.py` calls it for those before any window module is
imported, so they print where the GTK stack cannot load. On Linux the window
is `gtk/app.py`, in this same interpreter; a GTK stack that will not load, or
a session with no display, exits 1 with a pointer to `--cli`. On macOS the
window is a separate binary, so `macos.py` execs `Minx.app` from either
Applications folder, `/Applications` first since install.sh puts it there, with
`MINX_PYTHON` naming the interpreter it must run minx with (a Dock launch has
no shell to inherit one from, and falls back to what install.sh recorded in the
app's defaults). `MINX_APP` names the app outright; `MINX_APP_DIR` tells
install.sh where to put it, and an app put anywhere but the two Applications
folders is written into the launcher as `MINX_APP`, where `--uninstall` finds
it again. minx runs on Python 3.14
alone (`requires-python`, `.python-version`, install.sh's `PYTHON_SERIES`):
onnxruntime, under fastembed, has no wheel for a later series. On Linux
`SYSTEM_PYTHON` names the interpreter install.sh builds the venv on, which must
be 3.14; on macOS uv installs its newest 3.14 patch and the venv runs on that.

Either window then runs minx in a child process and speaks one protocol to it:
`bridge.py` rebinds `ui`'s output and gate functions to JSON lines on a pipe and
hands `cli` an `input()` that reads GUI lines, so startup, argv parsing, command
dispatch, exit codes and Ctrl+C all stay in minx and no window is a second
implementation of the harness. The protocol rides two pipes of its own, never
stdin or stdout, because a shell command minx runs inherits those, and the
child starts isolated (`python -I`), so no `PYTHON*` variable, user
site-packages directory or working directory reaches it. `minx --bridge`
speaks the same protocol to a program over stdin and stdout and keeps that
rule from inside: `bridge.serve` duplicates both onto descriptors of its own
before anything else runs, points fd 0 at the null device and fd 1 and
`sys.stdout` at stderr, so a command minx runs, a library's `print` and a
write straight to fd 1 all miss the event stream. Section 12 is the protocol
itself. Neither window
imports the harness to run it (the GTK one has `launch.answer_print_flags`
hand `--help` and `--version` to `cli.parse_args`, the one gate the `minx`
command and `python -m minx.gtk` share, and shares the leaf `controls.py` with
`ui`), and nothing in the harness imports either window. The price is that the bridge reaches into internals: `ui`'s writers
and gates (`_raw` and `_line` among them), `events.render_stream`,
`executors._run_live`, `executors._execute`, `engine.build_request`,
`engine.run_turn`, `engine.maybe_auto_compact`, `clienttools.ask`,
`cli.parse_args`, `cli.banner`,
`cli._init_readline`, `cli._repl_loop`, `cli.input`, and `commands._COMMANDS`
(it wraps `attach` and adds `ui-detach`). `tests/test_bridge.py` pins
every one of them, and `tests/test_protocol.py` pins the protocol itself: the
events the bridge emits, less `bridge.MACHINE_EVENTS` (`tool` and `call`,
which only a program reads), are exactly the ones both windows handle, neither
window reads a hello, vocabulary or snapshot field the bridge does not send
(the GTK reads resolved through loop variables and nested fields, and a read
the test cannot resolve fails it), and the hello carries a note for every tool
group, which both sidebars show.

`~/.minx/` holds everything minx keeps between sessions: `qdrant/` and
`mem0-history.db` (memory), `mem0/` (mem0's own config folder, kept here
through `MEM0_DIR`), `tools/` (user tools), `history` (readline, owner-only,
every line kept), `settings.json` (the saved settings, owner-only since MCP
bearer tokens ride it), `lock` (held by the running minx), and `output/`,
whose `<yyyymmdd>` folder for the session's start day receives images,
downloads, job logs, JSONL wire logs, and replies saved with `/save`. The
windows keep their own view state apart: the GTK text zoom in
`~/.config/minx/settings.ini`, the macOS zoom and interpreter path in the app's
defaults, its instance lock in `~/Library/Application Support/minx`. Memory's
keyword-search data, fastembed's `Qdrant/bm25` stopword lists, sits outside it
too, in `${XDG_CACHE_HOME:-~/.cache}/fastembed`, fetched from the Hugging Face
Hub on the first start. The day
folder is also the working directory of every subprocess minx starts (shell
commands, background jobs, `run_python`, user tools) and the root that
relative paths resolve against in `read_file`, `list_dir`, and `apply_patch`,
so anything a script writes or downloads lands there; `engine.instructions`
names the path so the model knows it, while `python`, `shell`, `apply_patch`
or user tools are on. `builtin_tools.configure(out_dir)` at
startup copies the path for the handlers that never see `Settings`. Startup
symlinks `~/Offline/MINX` to the output root, for a person browsing outputs;
`--bridge` serves a program and leaves the link alone. `--memory-dir` moves the lot;
`--out-dir` overrides the day folder alone.

## 3. The life of a turn

`cli._repl_loop` reads a line. Slash lines go to `commands.handle`;
everything else becomes a user message item and enters
`engine.run_turn(repl, pending)`:

1. **Build.** `build_request` takes its instructions from
   `engine.instructions(settings)`: the base (built-in or `--system`), the
   memory policy (`memory.INSTRUCTIONS`, or `--memory-instructions` in its
   place), the `create_tool` line when user tools are on, the working
   directory while `python`, `shell`, `apply_patch` or user tools are on, and
   the `# Memory digest` block when one is loaded. It pulls
   `tools[]` from `toolkit`, in stable order with stable bytes, and the
   `include[]` those tools need; `store: false` and `stream: True` are always
   set.
   `tool_choice: required` binds the turn's first request only; after a tool
   round the next request goes without it, as the Agents SDK's
   `reset_tool_choice` does, so a forced turn can end.
2. **Send and render.** The stall watchdog starts, then the request streams:
   through `Repl.connection`, the WebSocket `cli` opens before the first
   prompt, or through `client.responses.create` over HTTP in a `--prompt` run,
   while no connection stands, and for a request the connection refused. The
   wait for the first event is silence too. `events.render_stream` dispatches
   semantic events:
   text deltas through the `markdown` renderer, reasoning summaries dim (when
   enabled), tool progress as status lines, images to disk as their item
   completes, citations collected. The final Response object arrives on the
   terminal event; a stream that ends without one says so, and a renderer cut
   off mid-message still flushes its held tail. A stream cut off before its
   response, by Ctrl+C or by an error, is closed and counts as a call of
   unknown cost. The watchdog prints one dry line per silence gap.
3. **Book and commit.** The usage and the context's token count are taken
   first. Only `status == "completed"` commits: the sent items plus
   every output item but `image_generation_call` (which `store: false` cannot
   round-trip; the saved file and the reply carry it) append to
   `StatelessState.history` in one step, dumped by alias so the wire's field
   names come back as the API spelled them. Anything else does not advance.
   The reply text joins the transcript, its messages a blank line apart, and
   the sources, the download of cited container files and the usage line come
   last, so a Ctrl+C in a download costs nothing the response brought.
4. **Execute.** `executors.collect_work` filters the output for local work
   (`function_call`, `custom_tool_call`, `shell_call`, `apply_patch_call`,
   `mcp_approval_request`); `execute_all` runs each behind its gate and
   appends its `*_output` item the moment it exists, so an interrupt keeps
   every output that finished, and an executor that raises answers its own
   call with the error while the rest still run. Loop back to step 1 with
   those as `pending` until a response carries no work, or until it says
   something and every call in it is a client tool flagged `terminal`
   (`clienttools.ends_turn`): their outputs then join the history and the turn
   ends with no request answering them. A response of terminal calls alone, or
   one with no text after its last hosted call (`engine._last_words`), loops
   back like any tool round, so the model speaks after them.
5. **Settle.** On the clean exit: post-turn memory extraction fires in the
   background (`memory.auto_add`, with the turn's first user text and the
   final response's reply), and ephemeral tool outputs (fetch_news, and client
   tools flagged `ephemeral`) are
   stubbed out of history, those of an aborted turn too, whose call ids wait in
   `Repl.ephemeral_ids` for the next clean exit. The context's token count then
   goes back to what stood before the turn's first ephemeral output, a floor
   under what is left, so a thread that evicts every turn still reaches the
   compaction bound.
6. **Recover.** `finally`: an aborted turn is preserved: pending items the
   history lacks (the user message or executed tool outputs) join it
   and `executors.interrupted_outputs` answers any dangling calls, so the
   model keeps the context next turn. Before that, `engine._after_refusal`
   rules on what the API refused, the same whether a 400 says it or an error
   inside the stream, which arrives under a 200:
   - An error whose `param` names an input item past the history or the whole
     `input` (how the API names an attachment it cannot read), or whose code
     alone blames the input (`_INPUT_CODES`), blames what the request added. A
     new message is dropped, not kept, or it would fail every later request the
     same way; a tool's output is replaced by `executors.WITHHELD` and the turn
     goes on.
   - A context overflow on the turn's first request compacts
     (`responses.compact`) and retries once. In a tool round, or once an output
     item arrived, it preserves the turn and arms a forced compaction between
     turns (`maybe_auto_compact`, whose own bound is in section 7). A message
     that overflows an empty history, or is still over the window after that
     retry, is named as too large on its own and dropped, not kept.
   - A history too large for its own compaction is compacted with the outputs
     of its last tool round withheld (`compact_history`, for `/compact` too).

Ctrl+C mid-stream closes the connection the response came over and ends the
turn, which is then preserved like any other aborted turn; in `calc`, `run_python` or a user tool
it also ends the child, with everything the child started; mid-shell it kills
only that command, reports the interrupt to the model, and skips the call's
remaining commands. A bridge client's `interrupt` op ends the turn the same way and,
since the turn's next guard refuses to run, a shell command it kills ends the
turn too.

## 4. Tools: the canon

The rule this section exists to enforce: **everything a tool is and does
lives in the tool's own home** (its definition, its handler, its flags, its
approval rule), and the shared machinery only *references* tools, never
redefines them. A tool split across modules is the deviation. minx has no
decorator framework, so the colocated unit is a module (or file) exporting its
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

1. **Self-contained module tool** (`tools/news.py`, `check_job` in
   `tools/jobs.py`, every generated user tool file): `TOOL` (definition),
   `run(args)`, optional flags (`EPHEMERAL`). The reference shape; registries
   import `TOOL` and `run`, and nothing else about the tool appears elsewhere
   but its group's one-line note in `settings.TOOL_NOTES`, which both
   sidebars show.
2. **Simple builtin** (`builtin_tools.py`: `get_local_time`, `read_file`,
   `list_dir`, `calc`): trivial implementations whose home is the shared
   module; definition in `FUNCTION_DEFINITIONS`, handler beside it. `calc`
   evaluates in a child process, `builtin_tools.isolated` running the leaf
   `tools/arith.py`, so Ctrl+C can end a runaway power; the child lifts the
   interpreter's cap on integer digits, so integers stay exact.
3. **Subsystem tool** (`memory/__init__.py`: `search_memory`,
   `save_memory`): the implementation is a package, so the package owns
   `TOOL_DEFINITIONS` and `HANDLERS` beside `tool_search`/`save`;
   `builtin_tools` merges the handlers, `toolkit` appends the definitions.
4. **Custom (freeform) tool** (`run_python`): type `custom`, input is raw
   text, dispatched by item type and approval-gated in executors. Its source
   passes through `builtin_tools.python_source` (CR and CRLF to LF, as the
   interpreter reads them) before it is shown and before it runs. It runs as
   calc and user tools do, through `builtin_tools.isolated`: `python -I -X
   utf8`, so a module in the output folder cannot stand in for what the
   reviewed script imports and the locale decides nothing; in a session of its
   own, which Ctrl+C ends whole; and with its streams in temporary files, since
   a process the script leaves behind would hold a pipe open, and the call with
   it.
5. **API-native / hosted tool** (`web_search`, `image_generation`, `shell`,
   `apply_patch`, `code_interpreter`, `file_search`, `mcp`,
   `programmatic_tool_calling`): no local handler; either the API runs it or
   it arrives as its own item type that executors answers.
   `toolkit.build_tools` shapes their definitions from Settings.
   `programmatic_tool_calling` is the odd one: it runs nothing itself, and
   instead marks every function tool (memory's, `create_tool`'s and the user
   tools included), `run_python`, `shell`, `apply_patch`, `code_interpreter`
   and `mcp` `allowed_callers: ["direct", "programmatic"]` so the hosted
   runtime may drive them; `web_search`, `image_generation`, `file_search` and
   the runtime itself are left unmarked. Its own `program` items are never
   local work.
6. **Client tool** (`tools/clienttools.py`): a strict function tool a
   `--bridge` client declares at launch (`--client-tools`) and answers
   itself. Its home holds the checks (`parse`, reusing usertools'
   `strict_problem` and `builtin_names`), the flags (`terminal`, `ephemeral`,
   kept off the wire by `definitions`), and the call: `dispatch` parses the
   arguments, hands them to `ask`, which the bridge binds to its `call` event
   and the client's `result`, and checks the output against the shapes
   `function_call_output` takes (a string, or a list of `input_text` and
   base64 `input_image` items) before it can reach the history; anything else
   goes to the model as an error string. The declarations live in
   `Settings.client_tools` for the launch and are never saved.

### Registration and dispatch (machinery that only references)

- `toolkit.build_tools(settings)` assembles the wire array one group at a
  time in the fixed `settings.TOOL_KEYS` order, pulling definitions from
  each tool's home. Memory's two tools are appended unconditionally
  (memory is not a toggleable group), and `check_job` rides with the `shell`
  group, since a backgrounded shell call tells the model to call it. The
  `functions` group leaves out each tool in `Settings.disabled_functions`
  (`--function NAME=off`), and the client's tools follow the user tools.
  Never hand-write a schema here. `toolkit.call_kind` places a model's call
  item in its family (builtin, hosted, client, user or memory), which the
  bridge sends as the `tool` event the moment the item starts streaming.
- `builtin_tools._HANDLERS` is the function-call dispatch table: builtins,
  then `memory.HANDLERS`, then the module tools in `_MODULE_TOOLS`;
  `function_names()` reads it for `usertools`' reserved names.
  `parse_arguments` parses a call's JSON and requires an object, for
  `call_function(name, arguments)`, which then dispatches, and for
  `create_tool` alike.
- `builtin_tools.approval(name, arguments)` is the approval hook: it returns
  the question a function call needs answered, or None. The rules live beside
  their tools (`read_file` and `list_dir` ask for any path outside the output
  folder, symlinks resolved), and executors asks the question without
  knowing which tool raised it.
- `builtin_tools.EPHEMERAL_TOOLS` is derived from module-tool flags, never
  hand-listed.
- `usertools` owns everything model-authored and exposes
  `handles(name)`/`dispatch(name, arguments, auto)` so executors routes
  without naming tools; `auto` stands in for `create_tool`'s gate, and
  `dispatch` returns every failure as an error string. `clienttools` mirrors
  it with `find(settings, name)`/`dispatch(name, arguments)`, routed first.
- `executors._execute` is the top of dispatch, keyed on response item
  type. `engine.run_turn` collects ephemeral call ids
  (`executors.ephemeral_call_ids`: the module tools' flag and the client's)
  and evicts their
  bulky outputs from history when a turn finishes cleanly, an aborted turn's
  included.

No module outside a tool's home may hardcode that tool's name to change its
behavior. Presentation-only touches are the tolerated exception: friendlier
status labels, memory hit counts and the failure-vs-empty display in
`executors`; the needs-a-store and needs-a-server hints in `/tools` and both
sidebars; and the GTK window's highlighting picked from a gate's title, which
`test_markup.py` pins against the titles executors writes.

### Invariants a new tool must respect

- **Strict schema**: `strict: True`, `additionalProperties: false`, every
  property in `required`, optionals as nullable types (`["string",
  "null"]`), never by omission.
- **Prompt-cache stability**: the tools array must be byte-identical across
  a session and follow `TOOL_KEYS` order. Definitions are literals, built
  deterministically.
- **Errors are values**: handlers return `"error: ..."` strings;
  `call_function` wraps unexpected exceptions into the same shape, and
  `execute_all` is the net under every executor.
- **Side effects are approval-gated** through `ui.confirm` /
  `confirm_shell` in executors. `--yes` answers the y/N gates; `create_tool`
  is not among them, since reviewing model-authored code is the security
  boundary. `--auto`, or `/auto` mid-session, answers every gate there is:
  `background` at the shell (the narrower choice, so it outranks `--yes`
  there), yes everywhere else, tool creation included. The y/N gates read
  `settings.yes or settings.auto`, the shell gate takes both, and `yes` holds
  `--yes` alone, so `/auto off` leaves the gates as `--yes` set them;
  executors hands `settings.auto` to `usertools.dispatch` with each call, so
  `create_tool`'s gate reads the live flag too. Every gate with a body (shell
  commands, `run_python`, a patch, an MCP call's arguments, `create_tool`'s
  code) shows it through `ui.show_block`,
  which writes each hidden character as a visible escape; a question alone,
  such as the read and list gate's path, is control-stripped. A patch's question
  names the file the write lands in, symlinks resolved (a delete names the link
  itself), and says when a `create_file` replaces an existing file.
- **Ephemeral output**: bulk the model reads once and summarizes sets
  `EPHEMERAL = True` so history is not flooded.
- **Files land in the output folder**: a subprocess runs with
  `cwd=settings.out_dir` (`builtin_tools.workdir()` where no `Settings` is at
  hand), never reads the terminal's input, and a relative path goes through
  `builtin_tools.resolve_path`. A tool that writes or downloads does it
  there; nothing invents another location.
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
   `builtin_tools` merges. A tool that must ask first adds its rule to
   `builtin_tools._APPROVALS`.
3. Append its definition in `toolkit.build_tools`, in `TOOL_KEYS` order and
   wrapped in `_program_callable` like the other function tools; toggleable
   groups add a key to `TOOL_KEYS`/`DEFAULT_ENABLED` in settings.py and a note
   to `TOOL_NOTES` beside them, which the hello carries to both sidebars
   (`test_protocol.py` fails until every group has one), and
   `commands._tools` takes any suffix the group's `/tools` line needs.
4. Set `EPHEMERAL = True` only for bulk-read-once output.
5. Test: schema strictness, handler round-trip, toolkit gating.

### The tool builder (`create_tool`)

The model can author new shape-1 tools at runtime. `usertools` validates
the name (`[a-z][a-z0-9_]*` up to `API_FUNCTION_NAME_MAX`, 128 characters,
or fewer where the filesystem's `NAME_MAX` is tighter; no builtin
collision, and none with a tool the bridge's client declared), `_strictify`s the
schema (closed objects, all-required, recursing structurally so a property
literally named "properties" is not mistaken for a keyword, and refusing a
keyword strict mode does not take, or what it cannot close, rather than
shipping it), holds the definition to `strict_problem` (the schema in that
form with no `anyOf` at its root, every number finite, all text encodable),
normalizes the code's line endings as `run_python` does, parses it with `ast`
requiring a module-level `run` (never executing at load), compiles the file it
will write, `TOOL` first, refusing code that parses alone but does not compile
there (a leading `__future__` import), prompts unless auto stands in, persists
to `~/.minx/tools/<name>.py`, and registers. At startup every file there passes
the same checks (its name the file's stem, `strict_problem`, which holds
client tools as well, a module-level `run`, and it compiles) or is
skipped with a warning.
Calling a user tool runs the file in a fresh subprocess
(`builtin_tools.isolated`) with the arguments as JSON on stdin; a spawn failure
comes back as an error string, and a non-zero exit as one that tells the model
to fix and resubmit. There is no execution deadline: the tool runs to completion, and
Ctrl+C ends it.

## 5. Memory

One mem0 store, always on. Embedded Qdrant under `~/.minx/qdrant`,
extraction LLM `gpt-6-luna` at `reasoning_effort: high`
(`is_reasoning_model: True` is required twice over: mem0's name heuristic
matches only o1/o3/gpt-5 and misses this model, and mem0 forwards
`reasoning_effort` on that branch alone, so dropping the flag would send
temperature and silently lose the effort), embedder
`text-embedding-3-small`, SQLite history at `~/.minx/mem0-history.db`,
`user_id` from `--memory-user` or the OS user. Owner: `minx/memory/`: the
facade (`__init__.py`) holds the lock, the tool entry points, the digest
listener, and retention; the backend (`backends.py`) holds tiers,
supersession, and formatting. Library analysis:
[docu_mem0.md](docu_mem0.md).

**Opening the store.** `cli.main` takes `<memory-dir>/lock` before anything
else reads the directory, so a second minx on it stops with a plain reason
(exit 2) instead of failing inside Qdrant. Before mem0 is imported,
`Mem0Memory` sets what mem0 and its libraries read at import: `MEM0_DIR` to
`<memory-dir>/mem0` (mem0 writes its own config there), mem0's telemetry off,
fastembed's cache to `${XDG_CACHE_HOME:-~/.cache}/fastembed` (its own default
is the temp folder), and the Hugging Face Hub's progress bars and notices off;
values the user set stand. It holds the store folders
to the owner (0700, the history database 0600), refuses to start when
spaCy's `en_core_web_sm` is not installed (mem0 would download it
mid-session), and hides `OPENROUTER_API_KEY` while mem0 builds its clients,
since mem0 routes its LLM to OpenRouter whenever that variable is set. A
warmup search loads spaCy, fastembed and the collection eagerly, and the
capability check that follows requires both spaCy pipelines and BM25 keyword
search to be live, since mem0 drops any of them with a log line. Last comes
`_zero_deleted_text` (Privacy, below), which also opens mem0's entity store,
since mem0 clears a deleted memory's entities only once that is open. Every
failure there, and a first digest that cannot be read, is a
`MemoryBackendError` that stops startup (exit 2), the store it opened closed
first.

**Tiers.** Every entry carries `metadata.tier`:

| Tier | Written by | Meaning | Rendered as |
|---|---|---|---|
| `core` | `save_memory(core=true)`, `/memory core` | durable personal fact; always in the prompt via the digest | `[stamp · core]` |
| `saved` | `save_memory(core=false)`, `/memory add`, `/remember` | explicit archive fact | `[stamp · saved]` |
| `auto` | post-turn extraction | machine-inferred, unverified | `[stamp · auto]` |

Untagged entries render with no marker. Stamps are local time; each entry
renders on one line, its whitespace collapsed.

**The digest.** `digest()` = all core-tier entries, oldest first, as `-`
bullets, appended to the instructions under `# Memory digest`. Loaded once
at startup into `settings.memory_digest`; a listener (registered in cli.py,
fired by the facade after every save and forget) pushes the recomputed
digest so a core change lands in the first request after its write. Cost: one
prompt-cache miss per core change (none from gpt-6.2 on, whose instructions
follow the input and bill uncached on every request); identical recomputes
keep identical bytes and the cache. `/memory reload` reads it again and,
when the read fails, says so and keeps the last one.

**Supersession.** `save_memory(content, core, replaces)`: a non-null
`replaces` adds the fact, then deletes every entry that predates the add and
contains that needle (caseless, `casefold`, whitespace collapsed as every
listing shows it), across all tiers, under the same lock, and reports the
count. Add-then-delete is the atomicity guarantee: mem0 has no transaction, so
a failure between the two steps leaves the old fact standing rather than a
hole. Each victim is deleted on its own, and one that fails is named in the
result while the rest still go. mem0 is ADD-only and consolidates nothing, so
this is the only mechanism keeping a corrected fact from coexisting with its
contradiction. Blank needles delete nothing. Nothing gates it: the model can
delete any entry whose text it can quote. Human-side deletion is
`/memory forget <id:prefix|text>` (ids never match text and vice versa; text
matches as a needle does).

**Privacy.** mem0's history table keeps a row per change, and a delete's row
holds the deleted text; minx purges the history rows of every memory it
deletes, through mem0's own connection and lock, after a Ctrl+C mid-delete too.
Each purge also takes the rows of every memory mem0 has marked deleted, so one
that failed is made up for by the next. SQLite's `secure_delete` is on for
that database and for the two Qdrant keeps (the memories and their entities),
so a deleted text is zeroed rather than freed; text freed by a version that
left it off stays in the file until SQLite reuses the page or the file is
vacuumed. mem0's messages table keeps the last ten raw messages of the user's
scope (each extraction adds the user message and the reply), which minx
leaves as mem0 manages it.

**Honest failures.** `tool_search` makes one attempt (mem0's OpenAI client
already retries a transient failure, and any other fails the same again),
then returns an `error:` string; executors render it as "memory search
failed", visually distinct from "0 hit(s)", and `/memory` warns on it. An
empty query lists every entry, newest first, bounded only by the caller's own
`max_results`: enumeration the model otherwise has no way to get.

**Retention, two speeds, neither waited for.** Every write but `forget` goes
to the background writer: daemon threads in `memory._writes`, each starting
once the one before it has finished, so writes land in the order they were
asked for and a correction never lands before the fact it replaces. `forget`
runs on the caller's thread, once the writes queued before it have landed, so
a fact saved a moment ago is in the store when the forget looks for it.
`memory.save`, behind `save_memory`, `/memory add`, `/memory core` and
`/remember`, queues an explicit save, stored verbatim (`infer=False`), and
returns at once (`saving to the archive`); once the write lands, a status line
of its own gives the result, or a warning the failure. Both windows' memory
dialogs read the digest and the listing again on a status line as on an idle; a
search they show instead is repeated on an idle alone, since each one is a call
at OpenAI. After each completed turn with
user text and a reply, an extraction joins the same queue: mem0 gets the
turn's first user message text (attachments not included) and the final
response's reply (text written before a tool round is not included), tagged
`auto` and bounded by `_EXTRACTION_RULES` (user-stated durable facts only;
assistant statements, meta-chatter, and inference excluded). mem0 shows the
extraction call the ten stored memories most similar to the exchange and the
last ten raw messages of the scope, and skips a fact whose text hashes like
one of those ten or an earlier fact of the same batch. Neither the turn nor
the prompt waits for a write, but each holds the memory lock for its whole
call, so a memory search in the next turn waits until the writes before it
are done.

**Locking and lifecycle.** A module lock serializes all backend access
(embedded Qdrant is not thread-safe against the background writes). Both the
acquire and the exit-time flush wait without a deadline: a guessed span
cannot tell a slow write from a wedged one, so what bounds them is the HTTP
call underneath and, failing that, Ctrl+C, which raises through a blocking
acquire and a join alike (the write threads are daemons and die with the
process). A flush that Ctrl+C interrupted does not wait for the lock the
abandoned write holds; process exit closes the store. Otherwise exit closes
mem0's SQLite connection and the one embedded Qdrant client, which mem0's
entity store shares; mem0's own `close()` releases SQLite alone. `cli`
reports still-running background jobs before it flushes, so a second Ctrl+C
there cannot cost the report. `get_all` pages at the collection's own live
point count, so a listing is complete rather than capped, and newest first.

**Activity.** `Mem0Memory` counts the operations it hands mem0 that call
OpenAI, each as it is handed over: `searches` (the startup warmup and every
non-empty query), `saves` and `extractions`. `memory.activity()` reads them
with the extraction and embedding models from `backends.LLM_CONFIG` and
`EMBEDDING_MODEL`, for the bridge's idle `usage`; listing, `recent`, the
digest and `forget` stay local and count nothing. None of it is in the session
cost.

**Steering.** `engine.instructions()` appends `memory.INSTRUCTIONS` to
whatever base is set, so `--system` and `/system` replace the persona and never the
memory rules; `--memory-instructions` replaces the policy itself, or drops it
with `""`, and the tools and their descriptions stay. The block directs the model: search before asking for a
personal fact AND whenever a message references a person, title, work,
topic, or preference it might have context on; save durable facts the same
turn; the core criterion (name, age, pronouns, home location and timezone,
languages, profession, hard constraints, and standing tastes the user states
about themselves, so a plain "I love X" lands core, not `auto`);
replaces-on-change; distrust of `auto`. The save_memory tool description
repeats the core criterion, and the search_memory description says which
tiers were saved on purpose and which were extracted.

**Why this shape.**

- Tool-based recall, not per-turn injection (mem0's canonical pattern):
  injection bypasses the tool architecture, the raw user message is a bad
  query ("and in Paris?" retrieves garbage) while the model formulates good
  ones mid-conversation, and injected snippets tax every turn and fossilize
  into replayed history. Recall here costs one extra request, mostly cached
  prefix, and one embedding call, only when the model wants it.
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
- Not used, and why: OpenAI vector stores as the archive ($2.50 per 1k
  searches, and the archive would leave the machine); mem0's hosted platform
  and MCP (SaaS: the same objection); session resume as a memory substitute
  (conversation state, not facts).

## 6. Rendering and terminal discipline

All output funnels through `ui._raw`/`_line`, which track whether the
cursor sits at column 0 so status lines never tear a streamed paragraph; a
re-entrant lock keeps background threads (retention, stall watchdog, job
reaper) from interleaving mid-line, and a line from one of them that comes
while the main thread is midway through its own waits in `ui._held` until that
one ends. A line printed while the REPL prompt or a gate is
open erases the prompt's row, prints above it, and redraws the prompt with
what was typed so far. Untrusted text (model output, tool results, web titles)
is stripped of control bytes before it reaches the terminal: C0 apart from tab
and newline, DEL, the whole C1 block (a terminal that decodes C1 from UTF-8
reads U+009B as CSI, which would erase the line under review), the bidi
reordering controls, and the line and paragraph separators. Invisible joiners
stay, since stripping them would break emoji sequences and they cannot move
the cursor. The live shell tee goes through the windows' escape filter
(`controls.TermFilter`): carriage returns stay, every escape and control
goes, so an approved command printing what it fetched cannot move the cursor,
set a scroll region or write the clipboard around the next gate; the copy the
model gets keeps the bytes. `markdown.MarkdownStream` renders streamed
markdown incrementally (bold/italic/code/links and images as their labels, which render as markdown themselves/headers by level/
bullets/ordered items/quotes/fences/tables, hanging-indent word wrap measured
in terminal cells, OpenAI citation-token stripping) with one hard invariant:
**output is chunk-invariant**, the same text renders identically however the
deltas split it. A line wraps at a space or before a letter two cells wide,
since Chinese and Japanese put no space between words. The first row counts the
reply prefix, and a table or a code block that opens a reply starts on the row
below it, since its rows must line up. A tab at a line's start counts to the
next multiple of four columns, as in both windows. Emphasis has two spellings
and they never cross: only the
delimiter that opened a span may close it. A star, single or double, opens
only where a closer follows on the line, outside code spans, link labels and
destinations, and a star closes
only where CommonMark's flanking rules let it, as both windows read it, so
`rm *.tmp` and `f(*args) and g(*args)` keep their stars. The lookahead and the
render ask one function (`_closes`), so an opener is never taken without its
closer. `_` is read under
stricter rules than `*`, since identifiers carry underscores and losing one
renames the thing in front of the user: a lone `_` opens only where
CommonMark's flanking rules allow AND the rest of the line already holds a
closer; an underscore still inside the opener's own word settles it as a name
outright, so `_leading_underscore` keeps its marker whatever follows on the
line; and a run of two or more (`__init__`) is never a marker at all. The
renderer holds back only what later text decides: an emphasis opener until its
closer or the line's end, a bracket until its label and destination close or
the line ends, a fence's marker line until its newline, and a table until a line
that is not a row.
A marker is markup and never reaches the terminal: a fence's backticks or
tildes and its info string are consumed like an inline span's, and the block
renders under a dim `│` gutter at the opener's indent, verbatim and unwrapped,
until a run of the same character at least as long. A line of three or more
backticks with another backtick after the run is inline code, not a fence. A
table row splits at every pipe no backslash escapes, as both windows read it,
and a table is fitted rather than wrapped whole: its widest columns shrink
until the row fits the terminal, cells wrap inside the column they were given,
and a row stands as tall as its tallest cell.

A gate with a body to review shows it through `ui.show_block` before it asks,
which writes every hidden character (controls but tab and newline, format
characters, line and paragraph separators) as a visible escape, so a lone
carriage return cannot hide code behind the line under review; the question
itself, and a question with no body (the read and list gate), is
control-stripped, since it carries model-chosen paths.

With color off (`--no-color`, `NO_COLOR`, or output that is not a terminal) the
markdown renderer stands aside and the reply prints as the raw markdown the
model wrote, control bytes and citation tokens still stripped; the bridge
turns color off for exactly that, so the windows get raw markdown to render.

The windows render replies themselves, from the raw markdown the bridge sends.
GTK parses with markdown-it-py into native widgets, re-parsing only from the
last block that later text can still change (`markup.IncrementalParse`, equal
to a full parse at every length). A widget whose block's signature held is kept,
and the last one grows in place, inside a list, a quote or a table too. The
macOS window parses the same way with its own CommonMark block reader
(`MarkdownStream` in MinxKit) and leaves the views to SwiftUI. That reader
counts a tab to the next multiple of four columns, the whitespace after a quote
or list marker in columns too, starts a new list when the bullet or delimiter
changes, shows an image as a link to its source, and nests quotes and lists
`Markdown.maxNesting` deep (20, markdown-it's commonmark preset), past which
deeper markers read as text where GTK drops them. Reference-style links
(`[a][1]` under a `[1]: url` line) are the one construct it leaves unresolved,
which GTK resolves. Both send command output through a terminal
filter: escapes dropped, a carriage return rewriting the line, and a string
command left unterminated at a line break released as text rather than
swallowing everything after it. The same filter cleans what either window
echoes of minx's stderr to a launching terminal. On the GTK side it is
`controls.py`'s, the one the terminal tee uses, and `test_termtext.py`
compares the Swift filter's own spelling of its control set at every code
point.

## 7. Settings, pricing, limits

`Settings` is one dataclass holding everything that shapes a request plus
CLI behavior; `cli.build_settings` is the single argv translation point,
`/set` and `/tool` mutate it live (with validation that leaves settings
untouched on bad input). Price and context-window tables carry a
`MODEL_DATA_VERIFIED` date and degrade gracefully for unknown models
(cost estimation off, auto-compact disarmed, both announced). The price tables
hold the standard tier's rates, so a response served on another tier gets no
estimate either and marks the session estimate partial, its tokens still
counted. `SessionUsage.unpriced` counts those calls and the ones cut off
before their response, whose tokens nothing reports, so `cost_complete` is
`unpriced == 0` and a bridge client tells a fully priced turn by an
unchanged count across it. `/usage` counts a compaction call as it counts a turn.
Auto-compaction arms at `auto_compact_threshold` of the window, or at the most
input the model takes (the window less `MAX_OUTPUT_TOKENS`) where that comes
first, as it does on the 400,000-token models; or at `auto_compact_tokens`
(`--auto-compact-tokens`) in place of both, which holds across a model change
and needs no window data; a threshold of 0 still disarms all of it. The
shell/code_interpreter API rivalry is enforced in one place
(`Settings.enable_tool`). Every numeric limit is a named constant beside the
code it bounds, and one that refuses a value states the limit in its message.
The settings' own bounds (`MIN_OUTPUT_TOKENS`, 16, the API's own floor, and
`TEMPERATURE_RANGE`, `TOP_P_RANGE`, `AUTO_COMPACT_RANGE` and
`STALL_NOTICE_RANGE`) are held alike by the switch, `/set` and the saved file,
and the vocabularies, `MCP_APPROVALS` among them, live in settings.py alone:
the help text, every check and both sidebars read them from there.

Settings persist through `saved.py`, in three layers at startup: the
dataclass defaults, then `Saved.load` applying `<memory-dir>/settings.json`
(each entry checked, a bad one skipped with a warning), then
`build_settings` laying argv over both. `cli.main` holds the memory dir's lock
before any of it, so another minx cannot be rewriting the file meanwhile.
`Saved.track` snapshots that result, and `commands.handle` calls
`Saved.sync` after every command, which writes only what changed since the
last snapshot and drops any key whose value is back at its default; the new
state is committed only once the file holds it. That diff is what keeps
switches out of the file. It works on flat keys (one per scalar,
`tool.<group>`, `mcp.<label>`, `vector_store.<id>`), so a live change to a
list never saves the entries a switch added. The file is replaced whole
through a synced owner-only temp file. `/set reset` deletes the file first,
then runs `saved.restore_defaults`, so a delete that fails leaves the session
as it was; both sidebars end in a Defaults section whose Reset All Settings
button runs it after a confirmation. Neither touches memory, user tools or
the thread. The launch-only settings (`memory_instructions`,
`auto_compact_tokens`, `disabled_functions`, `client_tools` among them) have
no key in saved.py, so neither the file nor a reset touches them.

## 8. Testing

`pytest tests/ -q`: offline, about 14 seconds, no network, no API key. The
checks come from the `dev` extra, which install.sh leaves out and its rebuild
drops: `uv pip install --python .venv/bin/python -e '.[dev]'` after every
install.sh run. The
mem0 pipeline itself is exercised live (it needs network); its logic is
tested against a faked mem0 client (`test_mem0_backend.py`), the facade
against a fake backend (`test_memory_facade.py`). `tests/conftest.py`
restores every module singleton after each test and keeps mem0's folder out
of the real home, so the suite passes in any order. Conventions the suite
enforces and any change must keep:

- **Cache stability** (`test_cache_stability.py`): request prefix bytes
  identical across turns, tools in TOOL_KEYS order, rivals never coexist.
- **The request** (`test_engine.py`): each setting reaches the wire under the
  API's name and only when set, and the instructions carry what they promise.
- **The open connection** (`test_connection.py`): a request over it carries only
  what the API does not hold, and the whole history once that was edited; what it
  gives no response to goes over HTTP and is never asked twice once a response
  began; a response left before its end is never read as the next one's; a
  connection that will not open is told once.
- **Exit paths** (`test_run_turn.py`, `test_autocompact.py`): every way a
  turn dies leaves history free of unanswered tool calls (interrupt stubs
  answer them) while keeping the turn's context and every output that
  finished; a new message the API refused is dropped and a refused tool output
  withheld, a 400 and an error inside the stream alike; overflow recovery
  compacts-and-retries on the first request, preserves-and-arms after it, and
  compacts without the last outputs a history too large to compact whole; a
  call cut off counts as unpriced; a clean finish
  hands memory the first user text and the final reply, shows the sources,
  fetches cited container files and counts searches and images.
- **Security boundaries** (`test_executors.py`, `test_builtin_tools.py`,
  `test_content.py`, `test_stores.py`, `test_ui.py`, `test_events.py`,
  `test_news.py`, `test_jobs.py`, `test_usertools.py`): decline paths, the read gate outside
  the output folder, hostile filenames/stems never escape their directories,
  control bytes never reach the terminal and hidden ones are revealed at a
  gate, a feed body is parsed as data, job logs are unique and owner-only,
  capture caps hold with a note inside the budget.
- **Renderer chunk-invariance** (`test_markdown.py`): every feature is
  tested split across arbitrary delta boundaries; an emphasis opener is taken
  only with its closer; tables fit the width and hold their styles across a
  cell wrap.
- **The terminal's rows** (`test_ui.py`, `test_events.py`): the first row
  leaves room for the reply prefix, a background line waits for the open line,
  and an interrupted gate leaves its own row.
- **The patch engine** (`test_apply_patch.py`): anchors, end-of-file hunks,
  whitespace fuzz, the line-ending rules for LF, CRLF and mixed files, each
  refusal by name, and generative fuzz round-trips.
- **Memory honesty** (`test_memory_facade.py`, `test_mem0_backend.py`,
  executors tests): errors never render as zero hits nor a store not open as an
  empty one, the digest listener fires on save/forget, an interrupted one too,
  and never on search, a save returns before its write,
  writes land in the order asked and a forget after them, backend access is
  serialized,
  replaces deletes across tiers and purges the history it leaves, an
  interrupted or failed purge leaves nothing for good, a deleted text is gone
  from the files, a failing
  delete is named, and Ctrl+C at exit abandons rather than hangs.
- **Startup and the loop** (`test_startup.py`): the eager failures keep their
  exit codes; the memory-dir lock comes before the settings file and the
  store, the settings before the client, memory before the output link; Ctrl+C
  during startup exits 130 without a traceback; both exit paths flush
  retention; and nothing typed at the prompt (a bad command, a byte that is not
  UTF-8, a dying turn, Ctrl+C) ends the session.
- **The wire log** (`test_wire_log.py`): an MCP bearer token is redacted from
  the log and never from the live request, and the file is owner-only.
- **Saved settings** (`test_saved.py`, `test_startup.py`): switches never
  reach the file, a live change saves the group or the rival it switches along,
  a default leaves the file, bad entries warn and are dropped at the
  next save, the file is owner-only, argv outranks it at startup, and `/auto`
  and `/set reset` reach `create_tool`'s gate too.
- **The windows** (`test_bridge.py`, `test_protocol.py`, `test_backend.py`,
  `test_widgets.py`, `test_zoom.py`, `test_markup.py`, `test_termtext.py`,
  `test_memorylines.py`, `test_launch.py`, `test_macos.py`): the bridge's
  rebinding of minx internals and its protocol, the event set both windows
  handle, the spawn and its failure modes, the widgets on a real display (a
  streamed document showing what its whole text does at every step, a closed
  dialog freed with its content), the incremental parse against a full one, the
  memory dialog's parse of the lines the backend writes, and which variant a
  given argv and platform picks. The display-bound files skip where there is none.
- **The machine interface** (`test_bridge_stdio.py`, `test_clienttools.py`,
  `test_bridge.py`, `test_run_turn.py`): `minx --bridge` runs as a real child
  (`tests/bridge_child.py` scripts its OpenAI client and makes a library print
  on stdout and fd 1) and a scripted program drives it over its pipes through
  terminal, ephemeral and interrupted client tools, a stream gone quiet, and
  the usage numbers, with every stdout line an event, every stray print on
  stderr and one `idle` per request; a declaration or an output the API would
  refuse is refused, and an interrupt lands only inside its own turn step.
- **The spawns** (`test_spawns.py`): the modules that start processes are
  exactly the known four, and every spawn in them chooses its stdin and
  redirects its output, so no child reads the user's keystrokes or writes past
  minx.
- **The installer** (`test_install.py`): install.sh with a stub for every
  outside tool. A run killed while it builds or commits the venv leaves the last
  whole one to the next, the launcher names an app minx does not look for by its
  whole path, and a desktop tool that fails does not end the install. Nothing
  past the launcher on macOS, and no `--uninstall`, is reached.

Known gaps, so nobody reads the suite as wider than it is: `Mem0Memory`'s
construction is tested against a stand-in mem0 module (the environment set
before the import, the private folders, the hidden OpenRouter key, the
capability checks), and mem0's own classes are built offline where they need
no network: `OpenAILLM`, for what the extraction call carries,
`SQLiteManager`, which the history purge runs against, and the Qdrant store,
whose point count and BM25 probe minx reads and whose files a deleted text must
leave. What stays live-only is the config
dict mem0 parses, the warmup against real embeddings, spaCy and fastembed's
BM25 data, and `close()`.

Also run `.venv/bin/python -m ruff check src tests` and
`.venv/bin/python -m mypy src/minx`; both are clean and must stay so. mypy
skips `src/minx/gtk`: gi ships no stubs, so every widget is `Any` and what is
left to check is our annotations against untyped objects.

The macOS window carries its own checks, since none of it is Python:
`swift run --package-path macos minx-selftest .venv/bin/python`, from the
checkout, covers the protocol (every field of the idle snapshot), the markdown
blocks (a streamed reply parses as the whole text does, at every length), the
terminal filter, the UTF-8 carry of the stderr reader, the memory dialog's
reading of the digest, of listing and of search lines, review cards, the command
quoting, the walk through past input, the toast a chain of quiet commands
shares, the reason a refused request gives, the transcript's rows as minx's events grow
them (lines merged, a gate under its block, a command's output in its own row,
held text landing at a flush), the page for a start that failed, and the
bundled font; then, with an interpreter named, it boots the real bridge
through the real spawn and reads its hello, checks the child holds the
protocol descriptors alone, that a request and an event line many pipe reads
long cross whole and a burst of short ones arrives in order, that the memory
dialog reads the lines the backend itself writes, that Stop's SIGINT and Force
Quit's SIGKILL reach the child,
that minx's stderr reaches the terminal filtered and a terminal gone away is
no crash, and that a missing interpreter is an error. install.sh runs it before
assembling the app. It is an executable rather than an XCTest bundle because
XCTest ships with Xcode, and the Command Line Tools are all minx asks for.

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
  Settings, test in test_cli.py, row in docs/switches.md, and the switch counts
  in docs/switches.md and README.md updated. If it changes the request shape, prove byte-stability in
  test_cache_stability.py. If it also gets a slash command, give it a key in
  saved.py's `_SCALARS` with the check its value must pass.
- **New bridge event**: emit it in bridge.py, handle it as `_ev_<name>` in
  gtk/window.py, and add its case to `MinxEvent` in MinxKit's Protocol.swift
  and to `Session.handle`, which hands what shows as a row to MinxKit's
  `Transcript`, where the selftest reaches it. `test_protocol.py` fails until the bridge, the GTK
  handlers and the Swift decoder agree, and the Swift build fails until
  `Session.handle` covers the new case. A window that meets an event it does
  not know skips it, so an event only a program reads goes in
  `bridge.MACHINE_EVENTS` instead of the windows, and into section 12.
- **Touching memory**: read section 5 first (docu_mem0.md for the library
  itself). Any new store operation
  goes through the facade (lock, error stringification), and one that changes
  the store goes through its `_mutate` (digest refresh, then the listener);
  any change to what the model should do with memory updates BOTH
  `memory.INSTRUCTIONS` and the tool descriptions beside it.
- **Touching the request shape**: build_request assembles in a stable
  order; anything conditional must be conditional on session-stable
  settings, or it breaks the cache silently.
- **New streamed event**: events.py dispatch, ignore-unknown stays the
  default for forward compatibility.

## 10. Sharp edges worth knowing before they cut you

- One memory dir takes one minx: the second stops at startup on minx's own
  `lock` file, before the single-writer embedded Qdrant store is touched.
- `model_dump()` on fresh SDK output items warns on union variants newer
  than the SDK; every dump site passes `warnings=False`. The dumps minx
  resends or writes to the wire log also pass `by_alias=True`, since the SDK
  names the wire's `async` field `async_`, and resending that spelling is a
  400.
- The SDK streams over `httpx2`, and its exception tree is unrelated to
  `httpx`'s. `engine` catches both `httpx2.HTTPError` and `APIError` around
  stream iteration, because whether a transport failure there arrives as the
  transport's own error or wrapped in `APIConnectionError` depends on the SDK
  release, and `test_run_turn` pins the `httpx2` family: a test built on the
  legacy one passes against a handler that catches nothing.
- The open connection carries one response at a time and the API closes it
  after 60 minutes. A response left before its end would go on arriving in the
  next one's place, so `Connection.reopen` drops the socket and opens another
  in the background. `Connection._held` is a copy of the history the API holds
  there: once an eviction or a compaction has changed the thread, the next
  request no longer extends it and goes whole.
- The SDK encodes a request as strict UTF-8, so one lone surrogate in the
  history fails it and every request after it. A program's JSON can carry one,
  and Python makes one of an argv or file-name byte that is not UTF-8, so
  `content.encodable` writes each as `?` where text enters a request: the
  message (`cli`), an attachment's name, the instructions
  (`engine.instructions`) and every tool output (`executors.execute_all`). A
  tool definition that holds one is refused instead.
- shell and code_interpreter are mutually exclusive per request (API 400,
  undocumented); `enable_tool` displaces the rival.
- `max_output_length` on shell calls is a combined stdout+stderr character
  budget per command, not one pool the call's commands share, echoed back in
  the output item. minx cuts to the budget with a note inside it, so the model
  learns the output was cut.
- A background job runs every command and exits with the first failing
  command's status, as the foreground reports each one's own. A job whose
  shell exited but left processes in its group still counts as running: its
  status says so, the bridge lists it as running, `cli` reports it at exit, and
  `/jobs stop` still signals them. Once that group is seen empty the job is
  never probed again, since its number is then free for another program.
- readline is libedit on stock macOS: Ctrl+R needs the em-inc-search-prev
  binding, and prompt escapes must be wrapped in \001/\002.
- A one-shot `--prompt` run still flushes memory retention before exit, and
  exits 1 when its turn did not finish; Ctrl+C mid-flush abandons the write
  there and then.
- `/tool <name>` with no argument toggles the group, while a bare
  `--tool <name>` on argv always turns it on; argv also swallows the
  displaced-rival warning the REPL prints.
- `StreamContext` is rebuilt per API call, not per turn, so a turn that runs
  several tool rounds prints its source list once per round.
- The bridge rebinds harness internals by name, so renaming `_run_live`,
  `_init_readline` or a `_COMMANDS` key breaks both windows while every harness
  test still passes; `test_bridge.py` is the tripwire for what the bridge
  rebinds, and `test_protocol.py` for every command, `/set` and `/image` key
  and query either window sends.
- An `interrupt` op is served on the reader thread and becomes a SIGINT sent
  to the main thread alone, since only a signal there breaks the turn's wait
  (a stream read, a gate, a client tool's result, a shell command, a lock).
  `_thread.interrupt_main()` would not do: it trips the handler without a
  signal, so a blocked wait never returns to run it, and it ignores the mask
  under which `Channel.emit` writes a line whole. The signal goes out only
  while the main thread is inside `engine.run_turn` or the compaction after it
  (`Session.interruptible`); outside them the request is only marked stopped,
  and the turn's next `guard` raises instead. No compaction follows an
  interrupted turn (`Session.unless_ended`).
  `Session.on_sigint` drops a protocol SIGINT that lands after its step ended,
  so it can never reach `input()` and make a second `idle`; any other SIGINT
  raises as Ctrl+C always has. Request start and end take `Session._lock`,
  so an interrupt never names the request after the one it meant. A closing
  client (`Session.close`) signals the main thread only while a request runs,
  the last one ending with `cli._repl_loop`: what follows it is the flush of
  memory's writes, which a signal would abandon.
- The GTK window needs the venv to see the system PyGObject, so on Linux it is
  built with `--system-site-packages` on the system's own 3.14, whatever patch
  the distribution ships; a venv without it makes `import gi` fail. The macOS
  venv needs none of that, so it runs on uv's newest 3.14 patch. Every package,
  spaCy's `en_core_web_sm` among them, goes in through `uv pip`. On both, install.sh builds a fresh
  venv on every run, so each dependency resolves to its newest release inside
  `pyproject.toml`'s ranges and nothing an earlier install left behind
  survives. The old venv waits in `.venv.previous` until the new one has passed
  the install's checks (on macOS, the window's selftest, just before the app
  swap), and is put back if the run fails or is interrupted.
- A GTK child widget's signal handler that holds the dialog or view around it is
  a cycle Python's collector cannot see, so what was closed or removed is never
  freed. A handler holds the buffer alone, as `CodeView`'s Copy does, or reaches
  its dialog through `dialogs._weakly`; libadwaita keeps the sheet a dialog was
  shown on, so `_Dialog.do_unroot` takes the content off it.
- SwiftUI's `@State` is a macro in the current SDK and its plugin ships only
  with Xcode, so the window holds view state in `@StateObject` over the small
  `Local` box instead; everything else builds with the Command Line Tools.
- The macOS app takes an exclusive lock on
  `~/Library/Application Support/minx/instance.lock`, so a second launch raises
  the first window rather than failing later on the memory dir's lock. The
  descriptor is close-on-exec and the spawn closes every descriptor it does
  not hand over, so minx never inherits it.
- The macOS window compares the minx version in the hello with its own bundle
  version and says so when they differ; install.sh rebuilds both together.
- Only `commands.handle` saves settings. A change made anywhere else (a turn,
  the digest listener) lasts for the session alone, which is what keeps the
  memory digest out of the file. The windows' text zoom is theirs alone, so
  `/set reset` leaves it.
- Saving is a diff against the post-argv snapshot, so it records changes, not
  intent: `/effort low` under `--effort low` saves nothing. A command that
  switches a second key along (a server's or a store's group on, an API rival
  off) would lose it the same way wherever a launch switch had done so
  already, so `saved._written` names those keys and `sync` writes them too.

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
| Sampling (`temperature`, `top_p`) | wired, sent only at effort `none` | settings.py, engine.py |
| Function calling (strict) | wired; a `--bridge` client's own tools too, their outputs a string or `input_text` and `input_image` items | builtin_tools.py, memory/, clienttools.py, executors.py |
| Custom tool (freeform) | wired | run_python |
| Web search + citations + sources | wired | toolkit.py, events.py, ui.py |
| Image generation + edits + input images | wired; the final image is saved from the done item. Partial frames are not: minx never sends `partial_images`, and the one frame the API emits anyway is ignored | toolkit.py, events.py, content.py |
| Local shell contract | wired | executors.py |
| apply_patch (V4A) | wired | apply_patch.py, executors.py |
| Code interpreter + artifact download | wired, off by default; artifacts stream to disk | toolkit.py, stores.py |
| File search + vector stores | wired, off by default | stores.py, `/files` |
| Remote MCP + approvals | wired, off by default | toolkit.py, executors.py, `/mcp` |
| Programmatic tool calling (hosted JS runtime driving our tools) | wired, off by default | toolkit.py, executors.py, `/tool programmatic_tool_calling` |
| Fast mode / ultrafast service tiers | wired; `ultrafast` and `flex` warn as narrow values, `settings.NARROW_VALUES` naming the models each is limited to. `scale` is not offered: every Responses model rejects it (verified 2026-09-30) | `--service-tier`, `/set service_tier` |
| Multi-agent orchestration (beta) | not wired | docu_openai.md section 3 |
| models.retrieve | wired: the model is checked at startup, and `/model` and `/image model` check an id before switching | cli.py, commands.py |
| input_tokens.count | wired | `/tokens` |
| responses.compact | wired, with the session's full instructions, cache key and retention | `/compact`, auto-compact |
| Server-side compaction (`context_management`) | not wired, and not wanted under `store: false`: it would compact the input server-side while the local history stayed uncompacted, so the next turn would resend the full thread anyway. `responses.compact` hands the compacted items back, which is what a client owning its own history needs | engine.py |
| Chain / conversation state | not wired | docu_openai.md section 4 |
| `truncation`, `metadata` | not wired: truncation drops items off the front of a thread minx owns and compacts itself, and metadata is inert under `store: false` | engine.py |
| `stream_options.include_obfuscation` | not wired: setting it false trades a side-channel mitigation for bandwidth, which a local CLI does not need | engine.py |
| Structured outputs | used by `/save` to name a reply (a strict `json_schema` text format); `responses.parse` is not used | commands.py |
| WebSocket mode | wired for every turn of a session, one response at a time, no lanes and no steering; HTTP beneath it | connection.py |
| Background mode, prompt templates | not wired | docu_openai.md section 3 |
| Computer use, tool_search, skills | not wired | docu_openai.md sections 7.10, 7.11, 7.13 |
| Images/Audio/Realtime/Evals/Admin APIs | not wired | docu_openai.md section 10 |

## 12. The bridge protocol

What both windows and `minx --bridge` speak: one JSON object per line, UTF-8,
each way. A window runs `python -I -c "from minx.bridge import main; main()"
<request fd> <event fd> <switches>` over two pipes of its own (the GTK window's
boot line first puts the package's source root, passed ahead of the descriptors,
on `sys.path`); a program runs `minx --bridge <switches>` and writes requests to
its stdin and reads events from its stdout, while stderr carries everything else
minx and its libraries print, `--help` and a switch the parser refuses included.
Every switch works under both (`--client-tools` needs `--bridge`); a startup
check that fails arrives as an `out` error, then the exit. A line that is not a
JSON object, or an op the bridge does not know, is skipped. Closing stdin ends
the session: a running turn ends as on Ctrl+C, memory is flushed, and minx exits.

### Requests

| `op` | Fields | Effect |
|---|---|---|
| `line` | `id`, `text`, `history` | One REPL line, a message or a slash command. Lines queue; `busy` starts each, its one `idle` ends it. `history: true` keeps a one-line text in readline's history. |
| `answer` | `id`, `value` | Answers the `confirm` gate `id` with one of its `choices`; another id or value is ignored. |
| `result` | `id`, `output` | Answers the `call` `id`. `output` is a string, or a non-empty list of `{"type": "input_text", "text": ...}` and `{"type": "input_image", "image_url": "data:image/<png\|jpeg\|webp\|gif>;base64,...", "detail": "low\|high\|auto\|original"}` items, `detail` optional. Any other output reaches the model as an `error:` string and a `warn` line. A result for a call no longer waited on is dropped. |
| `interrupt` | `id` | Ends the turn of request `id` while that request runs, as Ctrl+C would: the stream, gate or call it waits on breaks, an unanswered call is stubbed as interrupted, the turn is kept in context, and the request ends with its one `idle`. For another id, or a request that runs no turn, it does nothing. The turn of a launch's `--prompt` has a null `id`, so no `interrupt` can name it: a SIGINT to the process ends it. |
| `query` | `id`, `name`, `arg` | A read-only lookup served even mid-turn, answered by `result`: `memory_list`, `memory_search` (`arg` the query), `memory_digest`, `jobs`, `job_log` (`arg` the job id). |

### Events

| `ev` | Fields | Meaning |
|---|---|---|
| `hello` | `minx_version`, `default_model`, `default_instructions`, `models`, `model_data_verified`, `tool_notes`, `vocab` | First, before minx starts. |
| `history` | `items` | readline's saved lines. |
| `busy` | `id`, `text` | Request `id` started; a `--prompt` from the launch arrives with a null `id` and its `text`. |
| `idle` | `id`, `state` | Request `id` finished (null before the first request); `state` is the session snapshot, its keys in `bridge.Session.snapshot`. |
| `out` | `kind`, `text` | A line: `status`, `info`, `plain`, `warn`, `error`, `line` or `raw`, control characters stripped. |
| `reply`, `delta`, `break` | `delta`: `text` | The reply starts, streams as raw markdown, and a line ends. |
| `dim` | `kind`, `text` | Side text: `reasoning`, `code`, `shell` or `dim`. |
| `block` | `title`, `body` | What a gate asks about, hidden characters written as escapes. |
| `confirm`, `confirm_end` | `id`, `prompt`, `choices`; `id`, `value` | A gate opens; it closes with the answer, `interrupted` on Ctrl+C. |
| `citations` | `urls`, `files` | The reply's sources: `urls` a list of `{"url": ..., "title": ...}`, `files` a list of file names. |
| `image` | `path` | An image saved in the output folder. |
| `shell_start`, `shell_end` | `command`; `outcome`, `interrupted` | One approved shell command runs. `outcome` is `{"type": "exit", "exit_code": ...}`, `{"type": "timeout"}`, or `{"type": "error"}` for a command that gave no result; `interrupted` is true when Ctrl+C ended it. |
| `result` | `id`, `ok`, `data` | A query's answer; `ok` false makes `data` the reason. `memory_list`: a list of entries, each a line of text. `memory_search`: text, a hit a line. `memory_digest`: text, or null with no core facts. `jobs`: a list of `{"id", "status", "running", "commands", "log"}` objects, `log` the path. `job_log`: the log as the commands printed it, escapes included. |
| `tool` | `name`, `kind` | A tool call starts, the moment the model emits it. `kind`: `builtin` (minx's functions, `run_python`, `shell`, `apply_patch`), `hosted` (`web_search`, `file_search`, `image_generation`, `code_interpreter`, `programmatic_tool_calling`, or an MCP call by its tool's name), `client`, `user` or `memory`. |
| `call` | `id`, `name`, `arguments` | A client tool's call, `arguments` parsed; the turn waits for the `result` with this `id`. |

Both windows skip `tool` and `call` (`bridge.MACHINE_EVENTS`).

`state.usage` in `idle`:

| Field | |
|---|---|
| `summary` | The text both windows show. |
| `cost` | The session's USD estimate, every digit. |
| `unpriced` | Calls whose cost is unknown so far: a response with no usage block, a stream cut off before its response, or a model or service tier the price tables lack. A turn was priced whole when it did not change across it. |
| `memory` | mem0's own OpenAI calls since start, by operation: `searches` (the startup warmup among them), `saves`, `extractions`, with `llm_model` and `embedding_model`. A search embeds its query, a save what it stores; an extraction is one LLM call plus the embeddings of the exchange, the facts and their entities (docu_mem0.md section 1). None of it is in `cost`. |

A turn with a terminal client tool, as a program sees it: the reply's words,
then the call, and one request in all.

```
in   {"op": "line", "id": 7, "text": "wave at me", "history": false}
out  {"ev": "busy", "id": 7}
out  {"ev": "reply"}
out  {"ev": "delta", "text": "On it."}
out  {"ev": "break"}
out  {"ev": "tool", "name": "perform", "kind": "client"}
out  {"ev": "out", "kind": "status", "text": "function call: perform"}
out  {"ev": "out", "kind": "status", "text": "perform({\"move\": \"wave\"})"}
out  {"ev": "call", "id": 1, "name": "perform", "arguments": {"move": "wave"}}
in   {"op": "result", "id": 1, "output": [{"type": "input_text", "text": "waved"}]}
out  {"ev": "break"}
out  {"ev": "idle", "id": 7, "state": {"usage": {"summary": "...", "cost": 0.000125, "unpriced": 0, "memory": {"searches": 1, "saves": 0, "extractions": 0, "llm_model": "gpt-6-luna", "embedding_model": "text-embedding-3-small"}}, ...}}
```
