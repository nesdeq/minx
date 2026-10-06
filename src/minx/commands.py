"""Slash commands: session control without leaving the REPL, each settings change saved as it lands."""

from __future__ import annotations

import datetime as dt
import json
import re
import shlex
import stat
from http import HTTPStatus
from pathlib import Path

from openai import APIError, APIStatusError

from minx import memory, saved, ui
from minx.core import content, engine, stores
from minx.settings import (
    CACHE_RETENTIONS,
    EFFORTS,
    IMAGE_BACKGROUNDS,
    IMAGE_FIDELITIES,
    IMAGE_FORMATS,
    IMAGE_QUALITIES,
    IMAGE_SIZES,
    MODEL_DATA_VERIFIED,
    REASONING_CONTEXTS,
    SEARCH_CONTEXT_SIZES,
    SERVICE_TIERS,
    SUMMARIES,
    TOOL_CHOICES,
    TOOL_KEYS,
    VERBOSITIES,
    McpServer,
    bounded_float,
    narrow_value_note,
    output_tokens,
    price_for,
    window_for,
)
from minx.tools import jobs, usertools

# The parameters POST /responses/input_tokens accepts that a stateless request carries.
_COUNT_KEYS = (
    "input",
    "instructions",
    "model",
    "parallel_tool_calls",
    "reasoning",
    "text",
    "tool_choice",
    "tools",
)

# The naming call for /save: a structured reply so the stem is never prose.
_FILENAME_INSTRUCTIONS = (
    "Name the document you are given. Reply with a filename stem only: a few "
    "lowercase ASCII words joined by hyphens, no extension, no path, specific "
    "to the document's subject so it stands out in a folder of many."
)
_FILENAME_FORMAT = {
    "type": "json_schema",
    "name": "filename",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {"stem": {"type": "string"}},
        "required": ["stem"],
        "additionalProperties": False,
    },
}
_SLUG_RE = re.compile(r"[^a-z0-9]+")

HELP = """\
/help                       this text
/exit, /quit                leave (Ctrl+D works too)
/new                        reset the conversation thread
/model [id]                 show or switch the model
/effort [none|minimal|low|medium|high|xhigh|max|off]  reasoning effort (off = model default)
/verbosity [low|medium|high|off]     text verbosity
/summary [auto|concise|detailed]     reasoning summary style
/reasoning [on|off]         show or hide reasoning summaries
/system [text]              show or replace the system instructions
/tools                      list tool groups, user tools, and their status
/tool <name> [on|off]       toggle one tool group
/tool rm <name>             delete a model-created user tool
/image [key value]          image tool settings (model size quality format
                            background fidelity)
/mcp [add <label> <url> [auth <token>] [approve always|never] | rm <label>]
                            manage remote MCP servers; bare /mcp lists them
/files [add <path> | store <id>]  vector stores for file_search; bare /files
                            lists attached store ids
/attach <path>              queue an image/PDF for the next message
/set <key> <value>          temperature top_p max_output_tokens service_tier
                            cache_retention reasoning_context tool_choice
                            web_context parallel stall_notice auto_compact
/set reset                  every setting back to its default and
                            settings.json deleted; memory is not touched
/auto [on|off]              answer every approval gate unasked: shell to the
                            background, the rest approved; bare toggles
/memory                     memory status; subcommands: list, search <q>,
                            add <text>, core <text>, forget <id:prefix|text>,
                            reload
/remember <text>            shorthand for /memory add
/jobs [id | stop <id>]      background shell jobs; bare lists them, id shows the
                            log, stop ends one (SIGTERM to its process group)
/tokens                     count input tokens for the current prompt prefix
/compact                    compact the conversation history
/stats [on|off]             show or hide the per-turn token/cost line
/usage                      session totals (memory's own mem0 calls not included)
/id                         state, response ids, cache key
/json [on|off]              JSONL request/response logging
/save [name]                write the last reply to the output folder as
                            <title>.md, titled by the model; a name puts it
                            where you say, numbered when the name is taken
/save all                   write the whole transcript to the output folder as
                            transcript-<stamp>.md, readable by you alone
"""


def handle(repl, line: str) -> bool:
    """Dispatches one slash command; returns False when the REPL should exit."""
    parts = line[1:].split(maxsplit=1)
    if not parts:
        return True
    name, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
    handler = _COMMANDS.get(name)
    if handler is None:
        ui.warn(f"unknown command /{name}; try /help")
        return True
    try:
        return handler(repl, arg) is not False
    except APIError as exc:
        ui.error(f"API error: {exc}")
        return True
    except OSError as exc:
        ui.error(str(exc))
        return True
    except ValueError as exc:
        ui.warn(str(exc))
        return True
    except RuntimeError as exc:
        # Path.expanduser raises this on an unknown ~user; it must not end the session
        ui.error(str(exc))
        return True
    except KeyboardInterrupt:
        ui.ensure_line_start()
        ui.warn("command interrupted")
        return True
    finally:
        _persist(repl)


def _persist(repl) -> None:
    """Saves whatever settings the command changed; a failed write warns and the session carries on."""
    if repl.saved is None:
        return
    try:
        repl.saved.sync(repl.settings)
    except OSError as exc:
        ui.warn(f"settings not saved: {exc}")


def _help(repl, arg: str):
    ui.info(HELP)


def _exit(repl, arg: str):
    return False


def _new(repl, arg: str):
    repl.state.reset()
    repl.last_context_tokens = 0
    ui.status("fresh thread started")


def _available(repl, model: str) -> bool:
    """Whether the API serves model to this key, asked before a switch so a typo is never saved; False has said why."""
    try:
        repl.client.models.retrieve(model)
    except APIStatusError as exc:
        if exc.status_code == HTTPStatus.NOT_FOUND:
            ui.warn(f"the API has no model {model!r} for this key; nothing changed")
        else:
            ui.warn(f"could not check model {model!r} (API {exc.status_code}: {exc}); nothing changed")
        return False
    except APIError as exc:
        ui.warn(f"could not check model {model!r} ({exc}); nothing changed")
        return False
    return True


def _model(repl, arg: str):
    if not arg:
        ui.info(f"model: {repl.settings.model}")
        ui.info(f"price/window tables verified {MODEL_DATA_VERIFIED}")
        return
    if not _available(repl, arg):
        return
    repl.settings.model = arg
    notes = []
    if not price_for(arg):
        notes.append("no local price data; costs will not be estimated")
    if not window_for(arg):
        notes.append("no context-window data; auto-compact will not arm")
    note = f" ({'; '.join(notes)})" if notes else ""
    ui.status(f"model = {arg}{note}")


def _choice_setter(attr: str, choices: tuple, clearable: bool = True):
    def setter(repl, arg: str):
        if not arg:
            ui.info(f"{attr}: {getattr(repl.settings, attr)}")
        elif clearable and arg in ("off", "default"):
            setattr(repl.settings, attr, None)
            ui.status(f"{attr} cleared (model default)")
        elif arg in choices:
            setattr(repl.settings, attr, arg)
            ui.status(f"{attr} = {arg}")
            note = narrow_value_note(attr, arg)
            if note:
                ui.warn(note)
        else:
            ui.warn(f"expected one of {', '.join(choices)}")

    return setter


def _bool_setter(attr: str, label: str, command: str):
    def setter(repl, arg: str):
        if arg in ("on", "off"):
            setattr(repl.settings, attr, arg == "on")
            ui.status(f"{label} {'shown' if arg == 'on' else 'hidden'}")
        elif arg:
            ui.warn(f"usage: /{command} [on|off]")
        else:
            ui.info(f"{label}: {'on' if getattr(repl.settings, attr) else 'off'}")

    return setter


def _system(repl, arg: str):
    if not arg:
        ui.info(repl.settings.instructions)
        return
    repl.settings.instructions = arg
    ui.status("instructions replaced")


def _tools(repl, arg: str):
    for key in TOOL_KEYS:
        mark = "on " if key in repl.settings.enabled_tools else "off"
        extra = ""
        if key == "file_search" and not repl.settings.vector_store_ids:
            extra = " (needs /files add or /files store)"
        if key == "mcp" and not repl.settings.mcp_servers:
            extra = " (needs /mcp add)"
        if key == "programmatic_tool_calling":
            extra = " (hosted runtime; gpt-5.6 and later)"
        ui.info(f"  {mark}  {key}{extra}")
    if repl.settings.usertools:
        ui.info(f"  on   create_tool (model-created tools; {usertools.count()} registered)")
        for line in usertools.listing():
            ui.info(f"         {line}")


def _tool(repl, arg: str):
    words = arg.split()
    if len(words) == 2 and words[0] == "rm":
        if usertools.remove(words[1]):
            ui.status(f"user tool {words[1]} deleted")
        else:
            ui.warn(f"no user tool named {words[1]!r}")
        return
    if not words or words[0] not in TOOL_KEYS or len(words) > 2 or (len(words) == 2 and words[1] not in ("on", "off")):
        ui.warn(f"usage: /tool <{('|'.join(TOOL_KEYS))}> [on|off] | /tool rm <name>")
        return
    key = words[0]
    turn_on = words[1] == "on" if len(words) > 1 else key not in repl.settings.enabled_tools
    if turn_on == (key in repl.settings.enabled_tools):
        ui.status(f"{key} is already {'on' if turn_on else 'off'}; nothing changed")
        return
    if turn_on:
        displaced = repl.settings.enable_tool(key)
        if displaced:
            ui.warn(f"{displaced} disabled: the API rejects shell + code_interpreter together")
    else:
        repl.settings.enabled_tools.discard(key)
    ui.status(f"{key} {'enabled' if turn_on else 'disabled'} (prompt prefix changed; cache resets next call)")


def _image(repl, arg: str):
    img = repl.settings.image
    if not arg:
        ui.info(
            f"model={img.model or '(server default)'} size={img.size} "
            f"quality={img.quality} format={img.output_format} "
            f"background={img.background} fidelity={img.input_fidelity or '(default)'}"
        )
        return
    words = arg.split()
    if len(words) != 2:
        ui.warn("usage: /image <key> <value>")
        return
    key, value = words
    valid = {
        "size": IMAGE_SIZES,
        "quality": IMAGE_QUALITIES,
        "format": IMAGE_FORMATS,
        "background": IMAGE_BACKGROUNDS,
        "fidelity": IMAGE_FIDELITIES,
    }
    if key == "model":
        if value in ("off", "default"):
            img.model = None
        elif _available(repl, value):
            img.model = value
        else:
            return
    elif key in valid:
        if value not in valid[key] and not (key == "fidelity" and value in ("off", "default")):
            ui.warn(f"expected one of {', '.join(valid[key])}")
            return
        if key == "fidelity":
            img.input_fidelity = None if value in ("off", "default") else value
        else:
            setattr(img, {"format": "output_format"}.get(key, key), value)
    else:
        ui.warn(f"unknown image key {key!r}")
        return
    ui.status(f"image {key} = {value}")


def _mcp(repl, arg: str):
    match shlex.split(arg):
        case ["add", label, url, *options] if label.strip() and url.strip():
            server = McpServer(label=label, url=url)
            while options:
                match options:
                    case ["auth", token, *rest]:
                        server.authorization = token
                    case ["approve", ("always" | "never") as policy, *rest]:
                        server.require_approval = policy
                    case [ignored, *rest]:
                        ui.warn(f"ignored: {ignored}")
                options = rest
            if repl.settings.add_mcp_server(server):
                ui.warn(f"MCP server {label} replaced: labels are unique")
            repl.settings.enable_tool("mcp")
            ui.status(f"MCP server {label} added ({server.require_approval} approval)")
        case ["rm", label]:
            kept = [s for s in repl.settings.mcp_servers if s.label != label]
            if len(kept) == len(repl.settings.mcp_servers):
                ui.warn(f"no MCP server labeled {label!r}; bare /mcp lists them")
                return
            repl.settings.mcp_servers = kept
            if not repl.settings.mcp_servers:
                repl.settings.enabled_tools.discard("mcp")
            ui.status(f"MCP server {label} removed")
        case []:
            for s in repl.settings.mcp_servers:
                ui.info(f"  {s.label}  {s.url}  approval={s.require_approval}")
            if not repl.settings.mcp_servers:
                ui.info("  no MCP servers configured")
        case _:
            ui.warn("usage: /mcp add <label> <url> [auth <token>] [approve always|never] | /mcp rm <label>")


def _files(repl, arg: str):
    words = arg.split(maxsplit=1)
    rest = words[1].strip() if len(words) == 2 else ""
    if rest and words[0] == "add":
        stores.add_file(repl.client, repl.settings, rest)
    elif rest and words[0] == "store" and len(rest.split()) == 1:
        if rest in repl.settings.vector_store_ids:
            ui.status(f"vector store {rest} is already attached; nothing changed")
            return
        repl.settings.vector_store_ids.append(rest)
        repl.settings.enable_tool("file_search")
        ui.status(f"vector store {rest} attached")
    elif not words:
        ids = repl.settings.vector_store_ids or ["(none)"]
        ui.info("  vector stores: " + ", ".join(ids))
    else:
        ui.warn("usage: /files add <path> | /files store <id>")


def _attach(repl, arg: str):
    if not arg:
        ui.warn("usage: /attach <path>")
        return
    repl.attachments.append(content.encode_attachment(arg))
    ui.status(f"attached for next message: {arg}")


def _auto(repl, arg: str):
    if arg not in ("", "on", "off"):
        ui.warn("usage: /auto [on|off]")
        return
    s = repl.settings
    s.auto = arg == "on" if arg else not s.auto
    usertools.set_auto(s.auto)
    if s.auto:
        ui.status("auto on: shell calls go to the background, every other gate is approved")
    elif s.yes:
        ui.status("auto off: --yes still approves every gate but tool creation")
    else:
        ui.status("auto off: every gate asks")


def _reset(repl) -> None:
    # the file goes first: a delete that fails leaves the session's settings as they were, never half reset
    deleted = repl.saved.clear() if repl.saved is not None else False
    saved.restore_defaults(repl.settings)
    usertools.set_auto(repl.settings.auto)
    if repl.saved is not None:
        repl.saved.track(repl.settings)
    file_note = "settings.json deleted" if deleted else "no settings.json to delete"
    ui.status(f"settings back to the built-in defaults, {file_note}; memory, user tools and this thread are kept")


def _set(repl, arg: str):
    if arg == "reset":
        _reset(repl)
        return
    words = arg.split(maxsplit=1)
    if len(words) != 2:
        ui.warn("usage: /set <key> <value> | /set reset")
        return
    key, value = words[0], words[1]
    s = repl.settings
    try:
        if key == "temperature":
            s.temperature = None if value == "off" else bounded_float(float(value), 0.0, 2.0, key)
            if s.temperature is not None and not s.sampling_allowed():
                ui.warn("temperature is sent only at reasoning effort none; /effort none sends it")
        elif key == "top_p":
            s.top_p = None if value == "off" else bounded_float(float(value), 0.0, 1.0, key)
            if s.top_p is not None and not s.sampling_allowed():
                ui.warn("top_p is sent only at reasoning effort none; /effort none sends it")
        elif key == "max_output_tokens":
            s.max_output_tokens = None if value == "off" else output_tokens(int(value), key)
        elif key == "service_tier":
            if value not in SERVICE_TIERS and value != "off":
                ui.warn(f"expected one of {', '.join(SERVICE_TIERS)}")
                return
            s.service_tier = None if value == "off" else value
            note = narrow_value_note("service_tier", s.service_tier)
            if note:
                ui.warn(note)
        elif key == "cache_retention":
            if value not in CACHE_RETENTIONS:
                ui.warn(f"expected one of {', '.join(CACHE_RETENTIONS)}")
                return
            s.cache_retention = value
            note = narrow_value_note("cache_retention", s.cache_retention)
            if note:
                ui.warn(note)
        elif key == "reasoning_context":
            if value not in REASONING_CONTEXTS and value != "off":
                ui.warn(f"expected one of {', '.join(REASONING_CONTEXTS)}")
                return
            s.reasoning_context = None if value == "off" else value
            note = narrow_value_note("reasoning_context", s.reasoning_context)
            if note:
                ui.warn(note)
        elif key == "tool_choice":
            if value not in TOOL_CHOICES:
                ui.warn(f"expected one of {', '.join(TOOL_CHOICES)}")
                return
            s.tool_choice = value
        elif key == "web_context":
            if value not in SEARCH_CONTEXT_SIZES and value != "off":
                ui.warn(f"expected one of {', '.join(SEARCH_CONTEXT_SIZES)}")
                return
            s.web_context_size = None if value == "off" else value
        elif key == "parallel":
            if value not in ("true", "false", "off"):
                ui.warn("expected true, false, or off")
                return
            s.parallel_tool_calls = None if value == "off" else value == "true"
        elif key == "stall_notice":
            s.stall_notice_seconds = (
                0.0 if value == "off" else bounded_float(float(value), 0.0, None, key)
            )
        elif key == "auto_compact":
            # a fraction of the context window, so 1.0 is the ceiling by definition
            s.auto_compact_threshold = (
                0.0 if value == "off" else bounded_float(float(value), 0.0, 1.0, key)
            )
        else:
            ui.warn(f"unknown key {key!r}")
            return
    except ValueError as exc:
        ui.warn(str(exc))
        return
    ui.status(f"{key} = {value}")


def _memory(repl, arg: str):
    if memory.get() is None:
        ui.warn("memory backend unavailable")  # unreachable after startup
        return
    words = arg.split(maxsplit=1)
    sub = words[0].lower() if words else ""
    rest = words[1].strip() if len(words) > 1 else ""
    if not sub:
        digest = "loaded" if repl.settings.memory_digest else "empty"
        ui.info(f"backend: mem0+auto | digest: {digest} | dir: {repl.settings.memory_dir}")
        ui.info("usage: /memory list | search <q> | add <text> | core <text> | forget <id:prefix|text> | reload")
    elif sub == "list":
        lines = memory.list_entries()
        if lines and lines[0].startswith("error:"):
            ui.warn(lines[0])
            return
        for line in lines:
            ui.info(f"  {line}")
        if not lines:
            ui.info("  (no memories)")
    elif sub == "search" and rest:
        _say(memory.tool_search(rest, None), ui.info)
    elif sub in ("add", "core", "forget") and rest:
        before = repl.settings.memory_digest
        if sub == "forget":
            result = memory.forget(rest)
        else:
            result = memory.tool_save(rest, sub == "core", None)
        # the digest listener already pushed any new digest into the prompt
        _say(result + (_DIGEST_CHANGED if repl.settings.memory_digest != before else ""), ui.status)
    elif sub == "reload":
        before = repl.settings.memory_digest
        try:
            repl.settings.memory_digest = memory.reload_digest()
        except Exception as exc:
            ui.warn(f"digest not reloaded ({type(exc).__name__}: {exc}); the last one stands")
            return
        ui.status("digest reloaded" + (_DIGEST_CHANGED if repl.settings.memory_digest != before else "; unchanged"))
    else:
        ui.warn("usage: /memory [list | search <q> | add <text> | core <text> | forget <id:prefix|text> | reload]")


_DIGEST_CHANGED = " (digest changed; prompt prefix and cache reset next call)"


def _say(result: str, report) -> None:
    """A memory result as a warning when it failed, else through report."""
    if result.startswith("error:"):
        ui.warn(result)
    else:
        report(result)


def _remember(repl, arg: str):
    if not arg:
        ui.warn("usage: /remember <text>")
        return
    _memory(repl, f"add {arg}")


def _job(arg: str):
    """The job an id names, or None after saying there is none."""
    try:
        job = jobs.get(int(arg))
    except ValueError:
        job = None
    if job is None:
        ui.warn(f"no job {arg!r}; /jobs lists them")
    return job


def _jobs(repl, arg: str):
    words = arg.split()
    if len(words) == 2 and words[0] == "stop":
        job = _job(words[1])
        if job is None:
            return
        if jobs.stop(job):
            ui.status(f"job {job.id} sent SIGTERM; /jobs {job.id} shows how it ended")
        else:
            ui.warn(f"job {job.id} has already finished")
        return
    if len(words) == 1:
        job = _job(words[0])
        if job is not None:
            ui.show_block(jobs.read_log(job) or "(no output yet)", f"job {job.id} ({jobs.describe(job)})")
        return
    if words:
        ui.warn("usage: /jobs [id | stop <id>]")
        return
    listed = jobs.listing()
    for job in listed:
        ui.info(f"  {job.id}  {jobs.describe(job)}  {job.commands[0] if job.commands else ''}")
    if not listed:
        ui.info("  no background jobs (answer a shell approval with 'b' to start one)")


def _tokens(repl, arg: str):
    request = engine.build_request(
        repl.settings, repl.state, repl.state.build_input([])
    )
    subset = {k: v for k, v in request.items() if k in _COUNT_KEYS}
    if not subset.get("input"):
        # the endpoint demands input, a chain id or a prompt; stateless has no chain, so one space stands in
        subset["input"] = " "
    result = repl.client.responses.input_tokens.count(**subset)
    ui.info(f"input tokens for the current prefix: {result.input_tokens:,}")


def _compact(repl, arg: str):
    if not repl.state.history:
        ui.info("history is empty")
        return
    before, after, used = engine.compact_history(repl)
    ui.status(f"compacted {before} -> {after} items ({used:,} tokens used)")


def _usage(repl, arg: str):
    ui.info(repl.usage.summary())
    ui.info("memory's own calls (extraction, embeddings) go through mem0 and are not counted")


def _id(repl, arg: str):
    ui.info(repl.state.describe())
    ui.info(f"prompt_cache_key: {repl.settings.cache_key}")
    ui.info(f"cache retention: {repl.settings.cache_retention}")


def _json(repl, arg: str):
    if arg in ("on", "off"):
        repl.settings.log_json = arg == "on"
    elif arg:
        ui.warn("usage: /json [on|off]")
        return
    ui.info(f"JSON logging: {'on' if repl.settings.log_json else 'off'}")


def _name_reply(repl, reply: str) -> str:
    """The model's filename stem for the reply; a failed call warns and falls back to a timestamp."""
    try:
        response = repl.client.responses.create(
            model=repl.settings.model,
            instructions=_FILENAME_INSTRUCTIONS,
            input=reply,
            text={"format": _FILENAME_FORMAT},
            store=False,
        )
        repl.usage.add(response.usage, repl.settings.model, 0, 0)
        raw = json.loads(response.output_text)["stem"]
        stem = _SLUG_RE.sub("-", raw.lower().removesuffix(".md")).strip("-")
        limit = content.name_max(repl.settings.out_dir)
        if limit is not None:
            stem = stem[: limit - len(".md")].rstrip("-")  # the model's stem is only as long as the filesystem takes
    except (APIError, ValueError, KeyError, TypeError, AttributeError) as exc:
        ui.warn(f"could not name the reply ({exc}); using a timestamp")
        stem = ""
    return stem or f"reply-{_stamp()}"


def _stamp() -> str:
    return dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")


def _save_transcript(repl) -> None:
    """The whole session as markdown, under a stamped name nobody else can read."""
    if not repl.transcript:
        ui.warn("no transcript to save yet")
        return
    path = content.unclaimed(repl.settings.out_dir / f"transcript-{_stamp()}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    # a full unredacted record, like the wire log: owner-only from the first byte
    path.touch(mode=stat.S_IRUSR | stat.S_IWUSR, exist_ok=False)
    path.write_text(
        "".join(f"## {who}\n\n{text.rstrip()}\n\n" for who, text in repl.transcript),
        encoding="utf-8",
    )
    ui.status(f"transcript saved to {path}")


def _save(repl, arg: str):
    if arg == "all":
        _save_transcript(repl)
        return
    reply = next((text for who, text in reversed(repl.transcript) if who == "minx"), None)
    if reply is None:
        ui.warn("no reply to save yet")
        return
    if arg:
        named = Path(arg).expanduser()
        if not named.is_absolute():
            named = repl.settings.out_dir / named
        path = content.unclaimed(named)  # a name already taken keeps its file; the reply goes beside it
    else:
        path = content.unclaimed(repl.settings.out_dir / f"{_name_reply(repl, reply)}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(reply if reply.endswith("\n") else reply + "\n", encoding="utf-8")
    taken = f" ({named.name} was taken)" if arg and path != named else ""
    ui.status(f"last reply saved to {path}{taken}")


_COMMANDS = {
    "help": _help,
    "exit": _exit,
    "quit": _exit,
    "new": _new,
    "model": _model,
    "effort": _choice_setter("effort", EFFORTS),
    "verbosity": _choice_setter("verbosity", VERBOSITIES),
    "summary": _choice_setter("summary", SUMMARIES, clearable=False),
    "reasoning": _bool_setter("show_reasoning", "reasoning summaries", "reasoning"),
    "system": _system,
    "tools": _tools,
    "tool": _tool,
    "image": _image,
    "mcp": _mcp,
    "files": _files,
    "attach": _attach,
    "memory": _memory,
    "remember": _remember,
    "set": _set,
    "auto": _auto,
    "jobs": _jobs,
    "tokens": _tokens,
    "compact": _compact,
    "stats": _bool_setter("stats", "per-turn stats", "stats"),
    "usage": _usage,
    "id": _id,
    "json": _json,
    "save": _save,
}
