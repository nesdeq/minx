# minx switches

46 switches plus `-h/--help`, the same set in the window, in the terminal and
under `--bridge`.
Every setting has exactly one spelling: no short aliases, no negated twins, and
prefix abbreviation is off, so each switch is typed in full and means only
itself. An empty value for a text switch is a usage error (exit 2), never
silently ignored.

**Live** names the slash command that changes the same setting mid-session.
Blank means the switch is settable only at launch. A live change, typed or made
in a window's sidebar, is saved and holds at every later start; a switch holds
for its own launch alone. [Saved settings](#saved-settings) has the rules.

## Session and one-shot

| Switch | Value | Default | Effect | Live |
|---|---|---|---|---|
| `--cli` | flag | the window | Runs in the terminal instead of opening this platform's window (GTK4 on Linux, SwiftUI on macOS). Only the bare token switches variants, so `--prompt=--cli` is still a prompt. | |
| `--bridge` | flag | the window | Serves a program instead of opening a window: requests on stdin, events on stdout, one JSON object per line ([the protocol](docu_codebase.md#12-the-bridge-protocol)). Everything else minx and its libraries print goes to stderr, `--help` included. Leaves `~/Offline/MINX` alone. Outranks `--cli`. | |
| `--version` | flag | | Prints minx's version and exits. The window variants answer it before a window opens, as they do `--help`. | |
| `--model` | model id | `gpt-6-luna` | Model for the session, asked of the API before the first turn: an id it does not serve stops startup (exit 1). An id absent from the price and window tables still runs, with cost estimation and auto-compact off, both announced at startup. | `/model` |
| `--prompt` | text | (REPL) | Under `--cli`: runs one turn, flushes memory and exits, with no banner and no REPL; the exit status is 1 when the turn did not finish. In the window and under `--bridge`: becomes the first message (its `busy` has a null id and carries the text), the session stays open, and a window's restart does not send it again. | |
| `--system` | text | built-in instructions | Replaces the built-in instructions; the memory policy, the `create_tool` line, the working-directory line and the core digest are still appended to them. For a file, pass `"$(cat path)"`. | `/system` |
| `--memory-instructions` | text, `""` allowed | memory's own policy | Replaces the memory policy appended to the instructions, verbatim, so start it with a space or a newline; `""` drops it. The memory tools and their descriptions stay. | |

The working-directory line rides the instructions only while `python`, `shell`
or `apply_patch` is on, or user tools are; without them it would name a folder
no tool of the session runs in.

## Reasoning and sampling

| Switch | Value | Default | Effect | Live |
|---|---|---|---|---|
| `--effort` | `none` `minimal` `low` `medium` `high` `xhigh` `max` | `xhigh` | Reasoning effort. Values with narrower model support warn when chosen: `none` is rejected by gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra, gpt-6.2-sol and the pro models, `minimal` is gpt-5 only, `max` is gpt-5.6 and later. The default, `xhigh`, is gpt-5.2 and later, and a launch with it does not warn; the pro models take no `low` either. `/effort off` leaves effort to the model. | `/effort` |
| `--verbosity` | `low` `medium` `high` | `low` | Text verbosity. | `/verbosity` |
| `--summary` | `auto` `concise` `detailed` | `auto` | Reasoning-summary style. Requested only when an effort other than `none` is set and summaries are shown. | `/summary` |
| `--reasoning` | flag | off | Requests reasoning summaries and shows them. | `/reasoning` |
| `--reasoning-context` | `auto` `current_turn` `all_turns` | unset | Which reasoning items replay on later turns; sent only with an effort set. `all_turns` is rejected by gpt-5.1, and warns. | `/set reasoning_context` |
| `--temperature` | 0.0 to 2.0 | unset | Sent only at effort `none`; with any other effort it is kept but not sent, and startup says so. Rejects nan, inf and out-of-range with exit 2. | `/set temperature` |
| `--top-p` | 0.0 to 1.0 | unset | Same rules as temperature. | `/set top_p` |
| `--max-output-tokens` | integer, at least 16 | unset | Caps output tokens per response, reasoning tokens included. Below 16, the API's own floor, is exit 2. | `/set max_output_tokens` |

## Request shape

| Switch | Value | Default | Effect | Live |
|---|---|---|---|---|
| `--service-tier` | `auto` `default` `flex` `priority` `fast` `ultrafast` | unset | Serving tier. `fast` and `priority` both select Fast mode. `ultrafast` serves gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra and gpt-6.2-sol only, and `flex` is unavailable on gpt-6.2-astra and gpt-6.2-sol; both warn. `scale` is not offered: every Responses model rejects it (verified 2026-09-30), and a saved one is skipped with a warning. The price tables hold the standard tier's rates, so a response served on another tier gets no cost estimate and marks the session estimate partial. | `/set service_tier` |
| `--cache-retention` | `in_memory` `24h` | `24h` | Prompt-cache retention window. `in_memory` is rejected by gpt-5.5 and later, and warns. | `/set cache_retention` |
| `--tool-choice` | `auto` `required` `none` | `auto` | Whether the model must call a tool. `required` binds a turn's first request only: after a tool round the next request goes without it, so the turn can end. | `/set tool_choice` |
| `--no-parallel-tools` | flag | API default | Sends `parallel_tool_calls: false`. | `/set parallel` |
| `--stall-notice` | seconds | `5.0` | Prints one notice per silence gap, counted from the moment a request goes out, so the wait for its first byte counts too. `0` disables. | `/set stall_notice` |
| `--auto-compact` | fraction 0 to 1 | `0.8` | Compacts history past that fraction of the context window, or at the most input the model takes (the window less its 128,000 output tokens) where that comes first. `0` disables compaction and overflow recovery, a token bound included. | `/set auto_compact` |
| `--auto-compact-tokens` | whole number, at least 1 | unset | Compacts history once a response's total tokens reach this count, in place of the fraction's bound, so a model change leaves it where it was; a model without window data compacts too. | |

## Tools

| Switch | Value | Default | Effect | Live |
|---|---|---|---|---|
| `--tool` | `GROUP` or `GROUP=on\|off`, repeatable | see below | Turns a tool group on (bare) or off. The line reads left to right and the last spec for a group decides. `shell` and `code_interpreter` are API rivals, so turning one on displaces the other. | `/tool <name> [on\|off]` |
| `--function` | `NAME` or `NAME=on\|off`, repeatable | all four on | Offers (bare) or withholds one tool of the `functions` group: `get_local_time`, `read_file`, `list_dir`, `calc`. The last spec for a tool decides; `--tool functions=off` still withholds all four. | |
| `--client-tools` | JSON array | none | Needs `--bridge`. The client's own tools, sent with minx's and answered by the client over the protocol; [their format](#client-tools). For a file, pass `"$(cat path)"`. | |
| `--mcp` | `LABEL=URL[;auth=TOKEN][;approve=always\|never]`, repeatable | none | Adds a remote MCP server and turns on the `mcp` group. A `;` inside the URL stays part of the URL. A label already in use, by an earlier `--mcp` or a saved server, keeps the later server, with a warning. | `/mcp add` |
| `--vector-store` | store id, repeatable | none | Attaches a vector store and turns on `file_search`. | `/files store` |
| `--web-context` | `low` `medium` `high` | unset | Web-search context size. | `/set web_context` |
| `--allow-domain` | domain, repeatable | empty | Web-search allowlist. Replaces the list rather than adding to it. | |
| `--block-domain` | domain, repeatable | empty | Web-search blocklist, same replacement rule. | |
| `--ci-memory` | `1g` `4g` `16g` `64g` | unset | Code-interpreter container memory. | |
| `--no-usertools` | flag | on | Disables `create_tool` and the tools it made: none of them is offered to the model. | |

Groups on by default: `functions`, `python`, `news`, `web_search`,
`image_generation`, `shell`, `apply_patch`. Off by default:
`code_interpreter`, `file_search`, `mcp`, `programmatic_tool_calling` (a
hosted runtime, and gpt-5.6 or later). `check_job`, which reports on a shell
call sent to the background, rides with `shell`.

### Client tools

Each entry of `--client-tools` is a strict function tool exactly as the API
takes it, plus two optional flags that are never sent:

```json
[
  {
    "type": "function",
    "name": "perform",
    "description": "Move the body.",
    "strict": true,
    "parameters": {
      "type": "object",
      "properties": {"move": {"type": "string"}},
      "required": ["move"],
      "additionalProperties": false
    },
    "terminal": true
  }
]
```

- `name`: the API's rule, `[a-zA-Z0-9_-]+` up to 128 characters, held by no
  built-in tool (the functions, memory's, `fetch_news`, `check_job`,
  `create_tool`, `run_python`) and declared once.
- `description` is a string.
- `strict` is `true` and `parameters` is an object schema already in strict
  form: every object closed with `additionalProperties: false`, every property
  in `required`, every number finite, no `anyOf` at its root, and none of the
  keywords strict mode refuses (`allOf`, `not`, `if`, `then`, `else`,
  `dependentRequired`, `dependentSchemas`) anywhere in it.
- No text in it holds an unpaired surrogate.
- `terminal` (default `false`): when a response says something and every call
  in it is to a terminal tool, their outputs join the history and the turn ends
  without another request; memory's extraction still runs on the turn's reply.
  A response of calls alone, or one that says nothing after its last hosted
  call (a web search among them), gets the next request as any tool round
  does, so the model speaks after them.
- `ephemeral` (default `false`): the call's output leaves the history once the
  turn ends cleanly, as `fetch_news`'s does.

A definition that breaks a rule stops startup (exit 2) naming its position in
the array. A user tool file by a client tool's name is skipped for that launch,
and `create_tool` refuses the name. Client tools ride after the user tools,
in the order declared, and a hosted program may call them when
`programmatic_tool_calling` is on.

## Image generation

| Switch | Value | Default | Effect | Live |
|---|---|---|---|---|
| `--image-model` | model id | server default | Overrides the image model. `/image model` asks the API for an id before switching to it. | `/image model` |
| `--image-size` | `auto` `1024x1024` `1024x1536` `1536x1024` | `auto` | Output size. | `/image size` |
| `--image-quality` | `auto` `low` `medium` `high` | `auto` | Render quality. | `/image quality` |
| `--image-format` | `png` `webp` `jpeg` | `png` | Output format. | `/image format` |
| `--image-background` | `auto` `transparent` `opaque` | `auto` | Background handling. | `/image background` |
| `--image-fidelity` | `low` `high` | unset | Input fidelity for edits. Omitted unless asked for, since gpt-image-2 rejects it. | `/image fidelity` |

## Paths and output

| Switch | Value | Default | Effect | Live |
|---|---|---|---|---|
| `--out-dir` | path | `<memory-dir>/output/<yyyymmdd>` | Everything minx produces goes here instead of the day's folder: images, downloads, job logs, wire logs, saved replies, and whatever shell commands, Python, user tools and patches write by a relative path, since they run in it. Taken as given, `~` expanded and a relative path made absolute against the directory minx starts in, as `--memory-dir`'s is. | |
| `--memory-dir` | path | `~/.minx` | What minx keeps between sessions: the Qdrant store, mem0's history database and its own folder, user tools, the input history, `settings.json`, and the output root. A running minx holds the `lock` file in it, so a second one on the same directory stops at startup with exit 2. | |
| `--memory-user` | id | OS user | mem0 `user_id`. | |
| `--stats` | flag | off | Per-turn token and cost line. | `/stats` |
| `--log-json` | flag | off | Logs requests and responses as JSONL under the output folder, readable by you alone. | `/json` |
| `--no-color` | flag | color on a tty | Drops ANSI color, width-aware wrapping and the markdown rendering: the reply prints as the raw markdown the model wrote, control bytes and citation tokens still stripped. `NO_COLOR` and output that is not a terminal do the same. Inert in the window, which renders replies itself. | |

## Approval

| Switch | Value | Default | Effect | Live |
|---|---|---|---|---|
| `--yes` | flag | off | Auto-approves the y/N gates: `run_python`, `apply_patch`, MCP calls, and reading or listing outside the output folder. Shell answers `yes` and runs in the foreground. `create_tool` still prompts. | |
| `--auto` | flag | off | Answers every gate: shell goes to the background as a detached job, everything else is approved, `create_tool` included. Outranks `--yes` at the shell gate. `/auto off` hands the gates back to `--yes` as launched. | `/auto` |

## Launch-only versus live

Every setting a slash command changes also has a switch, since a one-shot
`--prompt` run has no REPL to type into: 29 of the 46 switches. The other 17
are settable only at launch:

`--cli`, `--bridge`, `--version`, `--prompt`, `--memory-instructions`,
`--auto-compact-tokens`, `--function`, `--client-tools`, `--allow-domain`,
`--block-domain`, `--ci-memory`, `--out-dir`, `--memory-dir`, `--memory-user`,
`--no-usertools`, `--yes`, `--no-color`.

## Saved settings

Every setting with a slash command is saved the moment a command changes it,
to `settings.json` in the memory dir (`~/.minx/settings.json` unless
`--memory-dir` moves it). The file holds only what differs from the built-in
defaults: a setting changed back to its default leaves the file, and once
nothing is left the file goes too. It is rewritten whole through a synced temp
file and is readable by you alone, since an MCP server's bearer token is saved
with the server.

A start takes the memory dir's lock, then applies the defaults, then the file,
then the switches. A switch is never written back, so `--model` tries a model
without replacing the saved one. Tool groups, MCP servers and vector stores are
saved one entry each rather than as whole lists, so a live change to one of
them never carries along what `--tool`, `--mcp` or `--vector-store` added for
that launch. A server or store added live saves its group as on, and `shell` or
`code_interpreter` turned on live saves the other as off. A command that
changes nothing, such as `/effort low` under `--effort low`, saves nothing.

An entry that fails its check (an unknown key, a value outside the vocabulary,
a number out of range, a `max_output_tokens` under 16) is skipped with a
warning, and the next save drops it. A file that cannot be read as a JSON
object starts the session from the defaults, with a warning, and the next save
replaces it. A saved model the API does not serve stops startup (exit 1) with
the file named: `--model` gets past it for one launch, and in that session
`/set reset` clears it, or `/model` with a model other than the one `--model`
named saves over it. A saved `auto: true` is announced at every start without
`--auto`, since it answers every gate.

`/set reset`, or Reset All Settings at the bottom of either window's sidebar,
deletes the file first, then puts every setting a slash command changes back to
its built-in default at once, a launch's own switches included, and detaches
every MCP server and vector store; a delete that fails changes nothing. The
launch-only settings stay as launched, and memory, user tools and the current
thread are not touched.
