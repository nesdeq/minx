<h1 align="center">minx</h1>

<p align="center">
  <b>one endless ai conversation on a cheap model, in a native window or the terminal.</b><br>
  gtk4 on linux · swiftui on macos · openai responses api · persistent memory · prompt caching
</p>

<p align="center">
  <a href="LICENSE"><img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-c061cb?labelColor=1e1e2e"></a>
  <img alt="python 3.14" src="https://img.shields.io/badge/python-3.14-c061cb?labelColor=1e1e2e">
  <img alt="linux and macos" src="https://img.shields.io/badge/platform-linux_%7C_macos-c061cb?labelColor=1e1e2e">
  <img alt="openai responses api" src="https://img.shields.io/badge/openai-responses_api-c061cb?labelColor=1e1e2e">
</p>

<p align="center">
  <img src="docs/demo.gif" alt="minx, an ai chat assistant in the terminal: it saves a fact to memory, runs a shell command behind an approval gate, then recalls the fact in a new session and searches the web" width="820"><br>
  <sub>a real <code>minx --cli</code> session, waits on the model trimmed.</sub>
</p>

a cheap model with a 1m token window is all a day of ordinary conversation needs, if the harness does its part: `gpt-6-luna` at $0.10 per million input tokens, $0.01 cached, $0.50 out. minx gives it one thread that never ends, a prompt shaped for the cache, memory that outlives the session, and a real shell that asks first. no "new chat", no modes. the sibling of korsett, a coding agent built on the same bet.

## install

```sh
./install.sh
```

from a checkout. builds `.venv`, puts `minx` in `~/.local/bin`, and builds this platform's window; run it again after every pull, with minx closed. `./install.sh --uninstall` takes the launcher and the app back out and names what it leaves.

| | needs |
|---|---|
| linux | [uv](https://docs.astral.sh/uv/) and the system python 3.14 with pygobject, gtk 4, libadwaita 1.8+, gtksourceview 5 and glib's `GioUnix` typelib |
| macos 14+ | [uv](https://docs.astral.sh/uv/), which installs the newest python 3.14 for minx, and the swift 6 toolchain (`xcode-select --install`, no xcode) |

minx runs on python 3.14 alone: onnxruntime, under memory's keyword search, has no wheel for a later one. arch and cachyos: `sudo pacman -S git uv python python-gobject gtk4 libadwaita gtksourceview5 glib2`. on linux `SYSTEM_PYTHON=/path/to/python3.14` picks the interpreter the venv is built on. on macos `Minx.app` goes to `/Applications`, or with `MINX_APP_DIR="$HOME/Applications"` to your account alone.

## api key

minx reads `OPENAI_API_KEY` from its environment, so a terminal launch uses your shell's. a window started from the desktop inherits no shell: on macos it asks once and keeps the key in the keychain; on linux put `OPENAI_API_KEY=sk-...` in `~/.config/environment.d/openai.conf`, `chmod 600`, log out and back in.

## use

```sh
minx                              # the window
minx --cli                        # the terminal
minx --cli --prompt "question"    # one turn, then exit
minx --bridge                     # a program's minx: json lines on stdin and stdout
minx --help                       # all 46 switches
```

| switch | default | |
|---|---|---|
| `--model` | `gpt-6-luna` | asked of the api before the first turn |
| `--effort` | `xhigh` | `none` `minimal` `low` `medium` `high` `xhigh` `max` |
| `--tool GROUP[=on\|off]` | 7 of 11 groups on | `shell`, `python`, `web_search`, `mcp` and the rest |
| `--stats` | off | tokens and dollars after every turn |
| `--memory-dir` | `~/.minx` | one minx per memory folder |
| `--yes`, `--auto` | off | answer the approval gates for you |

29 of the 46 switches have a slash command that changes the same setting mid-session and saves it to `~/.minx/settings.json`. the full table: [docs/switches.md](docs/switches.md).

| key or command | |
|---|---|
| `return` | send |
| `shift+return` | new line, in the window |
| `escape`, or `ctrl+c` in the terminal | stop the turn |
| drop a file on the chat | attach it |
| `/model` `/effort` `/tool` `/set` | change a setting; `/set reset` goes back to the defaults |
| `/memory list\|search\|add\|core\|forget` | drive the memory store yourself |
| `/compact` | compact the history now |
| `/usage` | tokens and dollars for the session |
| `/save` | save the last reply, or the whole transcript |
| `/help` | the rest |

state is `~/.minx/`. everything minx produces lands in `~/.minx/output/<yyyymmdd>/`, which is also the working directory of every command it runs.

## how it works

- **one thread.** talk at length about one thing, ask for the weather, go back to the hard thing twenty messages up. history compacts itself at 80% of the context window, sooner on a model that takes less input.
- **shaped for the prompt cache.** instructions, tools and history are byte-identical from one turn to the next, so the prefix reads back from the cache at a tenth of the price.
- **memory that rides the prompt.** [mem0](https://github.com/mem0ai/mem0) on an embedded qdrant store, always on. core facts about you sit in the instructions of every request; the rest is an archive the model searches when a message touches it. a correction deletes what it replaces.
- **a real shell, asked first.** shell, python and `apply_patch` run on your machine, each call shown in full before it runs. `b` at the shell gate sends the command to the background as a job.
- **tools it writes itself.** when a capability is missing the model writes the tool, you read the code and approve it once, and it is callable from then on.
- **the rest is wired.** web search with the sources printed, image generation and rss news are on. code interpreter, file search, remote mcp and programmatic tool calling are off until you turn them on.
- **stateless.** every request carries `store: false`, and minx alone keeps the conversation. a session holds one connection open to the api and sends over it only what is new; without one, each request carries the whole conversation over http.
- **one harness, four faces.** both windows run the same minx in a child process, so every switch, slash command and gate works everywhere. `minx --bridge` hands a program that same protocol on stdin and stdout, plus tools of its own that it answers, typed events for each tool call, an interrupt, and the session's cost as numbers.

## what asks and what does not

| asks every time | runs without asking |
|---|---|
| shell commands, python runs, patches | the time, arithmetic, reads inside the output folder |
| reading or listing outside the output folder | the hosted tools (web search, image generation, code interpreter, file search), news feeds, job status |
| mcp calls on a server that wants approval | a tool you already approved, an mcp server added with `approve=never` |
| registering a new tool | memory: the model saves and deletes on its own |

a gate shows the exact text that will run, every hidden and control character written out as an escape. `--yes` answers every gate but tool creation; `--auto` and `/auto` answer all of them and send shell calls to the background.

open by design: a command runs with your whole environment, your api key included. arithmetic has no bound, so a huge power runs until ctrl+c. the news fetcher checks every redirect hop against private address space, but not a host that changes its dns answer between the check and the connection. `~/.minx/history` keeps every line you typed, readable by you alone. `/memory list` shows what memory holds.

## docs

the design, module by module: [docs/docu_codebase.md](docs/docu_codebase.md). the protocol a `--bridge` client speaks: [section 12](docs/docu_codebase.md#12-the-bridge-protocol) there. the api surface it drives: [docs/docu_openai.md](docs/docu_openai.md). the memory library: [docs/docu_mem0.md](docs/docu_mem0.md).

```sh
uv pip install --python .venv/bin/python -e '.[dev]'   # after each install.sh run
.venv/bin/python -m pytest tests/                       # offline, no key
.venv/bin/python -m ruff check src tests
.venv/bin/python -m mypy src/minx
swift run --package-path macos minx-selftest .venv/bin/python   # the macos window
```

## license

[MIT](LICENSE)
