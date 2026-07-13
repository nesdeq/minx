# How tools work in minx

Canon reference for adding and wiring tools. The rule this whole file exists to
enforce: **everything a tool is and does lives in the tool's own home** (its
definition, its handler, its flags), and the shared machinery only *references*
tools, never redefines them. A tool split across modules is the deviation.

## Primary sources

Read these before changing tool wiring; do not work from memory.

| Source | What it settles |
|---|---|
| [OpenAI Agents SDK, Tools](https://openai.github.io/openai-agents-python/ref/tool/) | `FunctionTool` colocates `name`, `description`, `params_json_schema`, `on_invoke_tool`, `strict_json_schema`, `is_enabled` on one unit. |
| [OpenAI Agents SDK, function_schema](https://openai.github.io/openai-agents-python/ref/function_schema/) | Name comes from the function, description from its docstring, params from its signature: one source, no separate schema. |
| [Responses API, function calling](https://developers.openai.com/api/docs/guides/function-calling) | Wire shape of a function tool: `type`, `name`, `description`, `parameters`, `strict`. |
| [Structured Outputs / strict schemas](https://developers.openai.com/api/docs/guides/structured-outputs) | Strict mode: `additionalProperties: false`, every property in `required`, optionals expressed as nullable types. |
| [Citation formatting](https://developers.openai.com/api/docs/guides/citation-formatting) | Inline citation delimiters (U+E200 open, U+E202 delimiter, U+E201 close) the renderer strips. |
| [docs/openai.md](openai.md) | Which Responses API params minx wires, and the prompt-cache rules the tools array must honor. |

The canon in one line: a tool is a single colocated unit binding an LLM-facing
definition to a local handler. minx has no decorator framework, so the unit is a
module (or a file) that exports its definition dict plus its `run`, mirroring the
SDK's `FunctionTool`.

## The shapes a tool takes here

Every local tool exposes two things in its home module: a **definition** (the
strict JSON schema sent to the API) and a **handler** (`run(args: dict) -> str`
for function tools; errors are returned as `"error: ..."` strings the model can
react to, never raised). Which module is "home" depends on where the tool's
implementation lives.

1. **Self-contained module tool** (`tools/news.py`, and every generated user
   tool file). The whole tool is one module: `TOOL` (definition), `run(args)`,
   and any flags (`EPHEMERAL`). This is the reference shape. Nothing about the
   tool appears anywhere else; registries import `news.TOOL` and `news.run`.

2. **Simple builtin** (`tools/builtin_tools.py`: `get_local_time`, `read_file`,
   `list_dir`, `check_job`, `calc`). The implementation is trivial and its home
   *is* `builtin_tools.py`, so the definition (in `FUNCTION_DEFINITIONS`) and the
   handler (`_get_local_time`, ...) sit together there. Colocated already, no
   separate module warranted.

3. **Subsystem tool** (`memory/__init__.py`: `search_memory`, `save_memory`).
   The implementation is a whole package, so the package owns the tools:
   `memory.TOOL_DEFINITIONS` and `memory.HANDLERS` live beside `tool_search` /
   `tool_save`. `builtin_tools` merges `memory.HANDLERS`; `toolkit` appends
   `memory.TOOL_DEFINITIONS`.

4. **Custom (freeform) tool** (`run_python`). Type `custom`, not `function`: its
   input arrives as raw text, not JSON. Definition (`PYTHON_TOOL_DEFINITION`) and
   handler (`run_python`) are colocated in `builtin_tools.py`. Dispatched by item
   type (`custom_tool_call`), approval-gated in `executors`.

5. **API-native / hosted tool** (`web_search`, `image_generation`, `shell`,
   `apply_patch`, `code_interpreter`, `file_search`, `mcp`). No local handler:
   the API runs these, or they arrive as their own response item types
   (`shell_call`, `apply_patch_call`, `mcp_approval_request`) that `executors`
   answers. `toolkit.build_tools` assembles their definitions from `Settings`.
   The colocation rule is about local handlers, so it does not apply; the "tool"
   here is just a settings-shaped definition.

## Registration and dispatch (the machinery that only references tools)

- **`toolkit.build_tools(settings)`** assembles the wire `tools[]` array, one
  enabled group at a time, in the fixed `settings.TOOL_KEYS` order. It pulls each
  group's definitions from that group's home (`builtin_tools.FUNCTION_DEFINITIONS`,
  `memory.TOOL_DEFINITIONS`, `news.TOOL`, `usertools.definitions()`, ...). Never
  hand-write a tool schema here.
- **`builtin_tools._HANDLERS`** is the function-call dispatch table: the builtin
  utilities, then `memory.HANDLERS`, then module tools (`{m.TOOL["name"]: m.run
  for m in _MODULE_TOOLS}`). `call_function(name, arguments)` parses the JSON
  arguments once and calls the handler.
- **`builtin_tools.EPHEMERAL_TOOLS`** is derived, not hand-listed: the names of
  module tools whose `EPHEMERAL` flag is true.
- **`usertools`** owns everything model-authored: `create_tool` and the loaded
  user tools. It exposes `handles(name)` / `dispatch(name, arguments)` so
  `executors` routes to it without naming any tool.
- **`executors._execute`** is the top of dispatch, keyed on the response item
  *type*: `function_call` -> usertools if it owns the name, else
  `builtin_tools.call_function`; `custom_tool_call` -> `run_python` (approval);
  `shell_call` / `apply_patch_call` / `mcp_approval_request` -> native handlers.
- **`engine.run_turn`** collects the `call_id`s of ephemeral tools it executed
  and, once the model has answered, calls `state.evict_ephemeral` so their bulky
  output stops re-shipping in stateless history.

No module outside a tool's home may hardcode that tool's name to change its
behavior. Presentation-only touches (a friendlier status label) are the one
tolerated exception and stay in `executors`.

## Invariants a new tool must respect

- **Strict schema.** `strict: True`, `additionalProperties: false`, every
  property in `required`; express optional arguments as nullable types
  (`["string", "null"]`), not by omission.
- **Prompt-cache stability.** The `tools[]` array must be byte-identical across a
  session and follow `TOOL_KEYS` order; a reorder or a per-turn-varying schema is
  a silent ~10x input-cost regression, never an error. Definitions are literals,
  built deterministically.
- **Errors are values.** A handler returns an `"error: ..."` string; it does not
  raise. `call_function` wraps unexpected exceptions into the same shape.
- **Side effects are approval-gated.** Anything that touches the machine goes
  through `ui.confirm` / `confirm_shell` in `executors`. `create_tool` prompts
  even under `--yes`: reviewing model-authored code is the security boundary.
- **Ephemeral output.** If a tool returns bulk the model reads once and
  summarizes (news), set `EPHEMERAL = True` so history is not flooded.

## Adding a function tool (checklist)

1. Put the definition and `run(args) -> str` in the tool's home: a new module if
   it has a real implementation (shape 1), `builtin_tools.py` if it is a trivial
   utility (shape 2), the owning package if it fronts a subsystem (shape 3).
2. Register the handler where dispatch can see it: a single-tool module goes in
   `builtin_tools._MODULE_TOOLS`; a subsystem exposes a `HANDLERS` map that
   `builtin_tools` merges.
3. Add its definition to the right group in `toolkit.build_tools`, in
   `TOOL_KEYS` order.
4. If it belongs to a toggleable group, add the key to `TOOL_KEYS` /
   `DEFAULT_ENABLED` in `settings.py`.
5. Set `EPHEMERAL = True` only if its output is bulk-read-once.
6. Test the schema is strict, the handler round-trips, and `toolkit` gates it on
   its setting.

## The tool builder (`create_tool` and user tools)

`create_tool` is minx's own realization of this canon at runtime: it lets the
model author a *new* self-contained tool (shape 1) as a file. The generated file
is exactly the reference shape: a `TOOL` definition literal plus `run(args) ->
str`. `usertools`:

- validates the name (`[a-z][a-z0-9_]{0,63}`, no collision with a builtin),
- runs `_strictify` on the schema so it satisfies strict mode,
- parses the code with `ast` (never executes it at load), requires a
  module-level `run`,
- always prompts for approval, even under `--yes`,
- persists the file to `~/.minx/tools/` and registers it.

Loading a persisted tool extracts the `TOOL` literal with `ast.literal_eval`
(the file is not imported); calling it runs the file in a fresh subprocess. So a
user tool obeys the same canon as a builtin: definition and handler colocated in
one unit, referenced by the registry, never redefined elsewhere.
