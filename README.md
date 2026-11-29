<div align="center">

<img src="src/minx/gtk/icons/hicolor/scalable/apps/local.minx.svg" width="88" alt="minx icon">

# minx

**One endless AI conversation, in a native window or your terminal.**

An OpenAI Responses API chat client for Linux (GTK4), macOS (SwiftUI) and the
command line, with persistent memory, a real local shell, and tools the model
writes itself.

![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)
![Platforms: Linux and macOS](https://img.shields.io/badge/platform-Linux_%7C_macOS-8250df)
![OpenAI Responses API](https://img.shields.io/badge/OpenAI-Responses_API-412991)

<img src="docs/demo.gif" width="820" alt="minx AI chat in the terminal: it saves a fact to memory, runs a shell command behind an approval gate, then recalls the fact in a new session and searches the web">

<sub>A real <code>minx --cli</code> session. Waits on the model are trimmed.</sub>

</div>

## Why minx

- **One thread, no friction.** No "new chat", no modes. Talk, ask for the
  weather, come back to the hard thing twenty messages up. History compacts
  itself at 80% of the context window.
- **Cheap by design.** Defaults to `gpt-6-luna`: 1M-token window, $0.10 per 1M
  input tokens, $0.01 cached, $0.50 output. The prompt prefix is byte-identical
  across turns, so the prompt cache hits.
- **It remembers you.** [mem0](https://github.com/mem0ai/mem0) on an embedded
  Qdrant store under `~/.minx`, always on. Core facts ride every request, the
  rest is searched on demand, and corrections replace what they correct.
- **It acts, and asks first.** Shell, Python and `apply_patch` file edits run
  on your machine, each call shown in full and approved by you. `b` at the
  shell gate sends a command to the background as a job.
- **It extends itself.** When a capability is missing the model writes the
  tool, you review the code once, and it stays callable.
- **Batteries included.** Web search with sources, image generation and RSS
  news are on by default. Code interpreter, file search, remote MCP servers and
  programmatic tool calling are one switch away.
- **Stateless.** Every request carries `store: false` and the full history. No
  response is kept at OpenAI.
- **One harness, three faces.** Both windows run the same minx in a child
  process, so every switch, slash command and approval gate works everywhere.

## Install

From a checkout, on either platform:

```sh
./install.sh
```

It builds `.venv`, installs minx into it, writes `~/.local/bin/minx`, and
builds this platform's window. Run it again after every pull, with minx closed.
`./install.sh --uninstall` removes the launcher and the app and lists what it
leaves for you to delete.

| | Linux | macOS |
|---|---|---|
| Window | GTK4 and libadwaita (GNOME) | SwiftUI, macOS 14 or later |
| Needs | [uv](https://docs.astral.sh/uv/), system Python 3.10+ with PyGObject, GTK 4, libadwaita 1.8+, GtkSourceView 5 and GLib's `GioUnix` typelib | [uv](https://docs.astral.sh/uv/) and the Swift 6 toolchain (`xcode-select --install`, no Xcode) |
| Installs | an app entry and icons beside the launcher | `Minx.app` in `/Applications`, or `MINX_APP_DIR="$HOME/Applications" ./install.sh` for your account alone |

Arch and CachyOS:

```sh
sudo pacman -S git uv python python-gobject gtk4 libadwaita gtksourceview5 glib2
```

`SYSTEM_PYTHON=/path/to/python3 ./install.sh` picks the interpreter the venv is
built on.

## API key

minx reads `OPENAI_API_KEY` from its environment, so a terminal launch uses
your shell's. A window started from the desktop inherits no shell:

- **macOS:** the window asks once and keeps the key in the Keychain.
- **Linux:** put `OPENAI_API_KEY=sk-...` in
  `~/.config/environment.d/openai.conf`, `chmod 600` it, then log out and in.

## Usage

```sh
minx                              # the window
minx --cli                        # the terminal
minx --cli --prompt "question"    # one turn, then exit
minx --help                       # all 41 switches
```

- 29 of the 41 switches have a slash command that changes the same setting
  mid-session: `/model`, `/effort`, `/tool`, `/set`, `/memory`, `/compact`,
  `/usage`, `/save`, and the rest under `/help`. Full table:
  [docs/switches.md](docs/switches.md).
- A setting changed mid-session is saved to `~/.minx/settings.json`. A switch
  holds for its own launch only. `/set reset` restores the defaults.
- In the window: Return sends, Shift+Return breaks a line, Escape stops the
  turn, and a dropped file is attached. The settings sidebar is F9 on Linux
  and ⌘, on macOS.
- Everything minx produces lands in `~/.minx/output/<yyyymmdd>/`, which is also
  the working directory of every command it runs.
- One minx per memory folder. `--memory-dir` gives a second one its own.

## Approval gates

| Asks every time | Runs without asking |
|---|---|
| Shell commands, Python runs, patches | Time, arithmetic, reads inside the output folder |
| Reading or listing outside the output folder | Hosted tools (web search, image generation, code interpreter, file search), news feeds, job status |
| MCP calls on a server that wants approval | A tool you already approved, an MCP server added with `approve=never` |
| Registering a new tool | Memory: the model saves and deletes on its own |

A gate shows the exact text that will run, hidden and control characters
written out as escapes. `--yes` answers every gate but tool creation. `--auto`
and `/auto` answer all of them and send shell calls to the background.

Open by design: a command runs with your whole environment, your API key
included. Arithmetic has no bound, so a huge power runs until Ctrl+C. The news
fetcher checks every redirect hop against private address space, but not a host
that changes its DNS answer between the check and the connection. The input
history in `~/.minx/history` keeps every line you typed, readable by you alone.
Check what memory holds with `/memory list` or the memory dialog.

## Docs and development

- [docs/switches.md](docs/switches.md): every switch and its slash command
- [docs/docu_codebase.md](docs/docu_codebase.md): the design, module by module
- [docs/docu_openai.md](docs/docu_openai.md): the OpenAI API surface it drives
- [docs/docu_mem0.md](docs/docu_mem0.md): the memory library

```sh
uv pip install --python .venv/bin/python -e '.[dev]'   # after each install.sh run
.venv/bin/python -m pytest tests/                       # offline, no key
.venv/bin/python -m ruff check src tests
.venv/bin/python -m mypy src/minx
swift run --package-path macos minx-selftest .venv/bin/python   # the macOS window
```

## License

[MIT](LICENSE)
