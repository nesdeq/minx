# minx

one conversation, endlessly. open it, type, read. talk at length about one
thing, ask for the weather, get a rundown on the news, go back to the complex
thing twenty messages up. no "new chat", no picking a mode for the problem, no
friction. adhd compatible.

it runs on the openai responses api, default `gpt-6-luna`, because a cheap
frontier model with a 1m token window is all a day of ordinary conversation
needs: $0.10 per million input tokens, $0.01 cached, $0.50 out. it has a real
shell on your machine, python, file editing, web search, image generation,
persistent memory, and it writes its own tools when something is missing.

bare `minx` opens a window: gtk4 on linux, swiftui on macos. `minx --cli` is the
same minx in the terminal: same switches, same slash commands, same approval
gates. both windows run minx's own code in a child process and talk to it over a
pipe, so neither is a second implementation of the harness.

## install

`./install.sh` on either platform. it builds `.venv`, installs minx editable,
pulls the spacy model memory needs, writes `~/.local/bin/minx`, and builds this
platform's window. run it again to update, `./install.sh --uninstall` to take
the launcher and the app back out.

**linux** wants gnome or another libadwaita desktop,
[uv](https://docs.astral.sh/uv/), and the system python (3.10 or later) with
pygobject, gtk 4, libadwaita 1.8 or later and gtksourceview 5. on arch and
cachyos:

```sh
sudo pacman -S git uv python python-gobject gtk4 libadwaita gtksourceview5
./install.sh
```

the venv is built on the system python with `--system-site-packages`, since
that is where pygobject lives. the installer writes an app entry and the icons
alongside the launcher.

**macos** wants 14 or later, [uv](https://docs.astral.sh/uv/), and the swift
toolchain from the command line tools (`xcode-select --install`). xcode itself
is not needed.

```sh
./install.sh
```

nothing in the window comes from the system here, so the venv is a plain one on
any python 3.10 or later, or one uv fetches. the installer builds the swiftui
app, runs its own checks against your venv, and puts `Minx.app` in
`/Applications`, replacing the one already there. that takes an admin account;
`MINX_APP_DIR="$HOME/Applications" ./install.sh` installs it for your account
alone instead, and the `minx` command looks in both folders either way,
`/Applications` first.

## the api key

minx reads `OPENAI_API_KEY` from its environment, so a terminal launch inherits
your shell's. a window started from the desktop inherits nothing.

on macos the window asks once and keeps the key in the keychain. on linux put it
where the desktop session sees it: one line `OPENAI_API_KEY=sk-...` in
`~/.config/environment.d/openai.conf`, `chmod 600`, log out and back in.

## use

```sh
minx                              # the window
minx --cli                        # the terminal
minx --cli --prompt "question"    # one turn, then exit
minx --help                       # all 40 switches
```

every switch works in every variant, and 29 of them have a slash command that
changes the same setting mid-session: `/model`, `/effort`, `/tool`, `/set`,
`/memory`, `/compact`, `/usage`, `/save`, and the rest under `/help`. the full
table is in [docs/switches.md](docs/switches.md).

a setting you change mid-session, by command or in a sidebar, is saved in
`~/.minx/settings.json` and holds at every later start, in the terminal and
both windows alike. a switch holds for its own launch and is never saved, so
`--model` tries a model without replacing yours. `/set reset`, or reset all
settings at the bottom of the settings sidebar, goes back to the defaults and
leaves memory alone.
`/auto` answers every approval gate for you, shell calls to the
background, until `/auto off`; it is saved like the rest.

in the window: return sends, shift+return breaks a line (option+return does too
on macos), escape stops the turn, up and down walk what you typed before, and
dropping a file on the chat attaches it. approval gates sit under the thing they are asking about. replies arrive as
markdown and become real widgets. the settings sidebar is f9 on linux and ⌘, on
macos; every control in it runs one of minx's own slash commands.

one window at a time: the memory store takes a single writer, so a second
instance is refused and the running one comes forward.

## what it does

the model gets a real shell on your machine, approved call by call, and `b` at
the gate sends the command to the background as a detached job it can ask about
later. it gets python, apply_patch for file edits, web search with the sources
printed under the reply, image generation, a few small function tools (time,
read a file, list a directory, arithmetic), and curated rss behind `!news`,
`!games` and `!finance`. when a capability is missing it writes the tool
itself: you read the code, approve it once, and it lives in `~/.minx/tools`
and is callable from then on. code interpreter, file search over vector stores,
remote mcp servers and programmatic tool calling are wired too, off until you
turn them on.

memory is mem0 on an embedded qdrant store under `~/.minx`, always on, no off
switch and no fallback. durable facts about you are the core tier and ride the
instructions of every request, so the model knows them without looking; the
rest sits in an archive it searches when your message touches something it
might already have context on. after every turn a background thread extracts
what you actually stated and files it as `auto`, marked unverified wherever it
shows up. a correction deletes the fact it corrects instead of sitting next to
it. you drive the same store with `/memory list|search|add|core|forget` or the
memory dialog. it takes one writer at a time, so a window and a terminal minx
cannot share it; give one of them `--memory-dir`.

every call is stateless: `store: false`, the whole conversation resent,
reasoning items travelling back encrypted, nothing retrievable left at openai.
the durable prefix is byte-identical across turns so the prompt cache hits at a
tenth of the price, and history compacts itself at 80% of the window, or on the
400 when a single turn overruns it. `/stats` prints tokens and dollars per
turn, `/usage` the session.

everything minx produces lands in `~/.minx/output/<yyyymmdd>/`: images,
downloads, job logs, wire logs, replies saved with `/save`. that folder is also
the working directory of every shell command, python run, user tool and patch,
so whatever they write lands there too, and `~/Offline/MINX` points at the
root.

## the rest

the design, module by module, is in
[docs/docu_codebase.md](docs/docu_codebase.md); the api surface it drives in
[docs/docu_openai.md](docs/docu_openai.md); the memory library in
[docs/docu_mem0.md](docs/docu_mem0.md). `pytest tests/` is offline and needs no
key, `ruff check src tests` and `mypy src/minx` are clean and stay that way. the
macos window is its own swift package under `macos/`, and
`swift run minx-selftest .venv/bin/python` checks it the same way, offline but
for the one check that boots the real bridge.
