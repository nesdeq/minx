"""The bridge: minx's ui as protocol events, its gates, its REPL input, and its hooks."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import types

import pytest

from minx import bridge, cli, commands, memory, settings, ui
from minx.core import conversation, engine, events
from minx.tools import builtin_tools, clienttools, executors, jobs

# every name bind() writes, by module: restore_minx puts each back, and a tripwire test holds bind() to this list
BOUND = {
    ui: (
        "status", "info", "plain", "warn", "error", "_line", "_raw", "ensure_line_start", "newline",
        "rule", "write_reply_prefix", "write_delta", "write_dim", "show_block", "confirm",
        "confirm_shell", "print_citations", "_color",
    ),
    events: ("render_stream",),
    executors: ("_run_live", "_execute"),
    engine: ("build_request", "run_turn", "maybe_auto_compact"),
    clienttools: ("ask",),
    cli: ("parse_args", "banner", "_init_readline", "_repl_loop", "input"),
}
RLO = chr(0x202E)
# the bound test_jobs.py's waits use; every path waited on here finishes in milliseconds
WAIT_SECONDS = 5.0
_ABSENT = object()


class Recorder:
    """A Channel that keeps what it would have written."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def emit(self, event: str, **fields) -> None:
        json.dumps(fields)  # every event must survive the wire
        self.events.append((event, fields))

    def kinds(self) -> list[str]:
        return [event for event, _ in self.events]

    def of(self, kind: str) -> list[dict]:
        return [fields for event, fields in self.events if event == kind]


@pytest.fixture
def restore_minx(monkeypatch):
    """Every name in BOUND put back after the test, a missing one removed again, and commands._COMMANDS handed over as a copy."""
    for module, names in BOUND.items():
        for name in names:
            monkeypatch.setattr(module, name, getattr(module, name, None), raising=False)
    monkeypatch.setattr(commands, "_COMMANDS", dict(commands._COMMANDS))


@pytest.fixture
def session(restore_minx):
    s = bridge.Session(Recorder())
    s.inbox = bridge.Inbox(-1, s)
    s.bind()
    return s


def test_restore_minx_puts_back_every_name_bind_writes(restore_minx, monkeypatch):
    # a rebinding bind() gains that BOUND lacks would leave a dead session behind for every later test
    monkeypatch.setattr(ui, "_color", True)  # so bind's switch to False shows
    before = {module: dict(vars(module)) for module in BOUND}
    bridge.Session(Recorder()).bind()
    written = {
        (module.__name__, name)
        for module, seen in before.items()
        for name, value in vars(module).items()
        if seen.get(name, _ABSENT) is not value
    }
    assert written == {(module.__name__, name) for module, names in BOUND.items() for name in names}


def test_bind_wraps_the_renderer_the_shell_tee_and_readline_setup(session):
    assert events.render_stream.__qualname__ == "Session.render_stream.<locals>.render"
    assert executors._run_live.__qualname__ == "Session.run_live.<locals>.run"
    assert cli._init_readline.__qualname__ == "Session.init_readline.<locals>.init"


def make_repl() -> engine.Repl:
    return engine.Repl(
        client=None,
        settings=settings.Settings(),
        state=conversation.StatelessState(),
        usage=conversation.SessionUsage(),
    )


def test_lines_become_out_events_without_controls(session):
    ui.status("s\x1b[31m")
    ui.info("i")
    ui.plain("p")
    ui.warn("w" + RLO)
    ui.error("e\x9b")
    assert session.channel.of("out") == [
        {"kind": "status", "text": "s[31m"},
        {"kind": "info", "text": "i"},
        {"kind": "plain", "text": "p"},
        {"kind": "warn", "text": "w"},
        {"kind": "error", "text": "e"},
    ]


def test_the_usage_line_arrives_whole(session):
    usage = types.SimpleNamespace(
        input_tokens=10,
        output_tokens=5,
        input_tokens_details=types.SimpleNamespace(cached_tokens=4),
        output_tokens_details=types.SimpleNamespace(reasoning_tokens=0),
    )
    ui.print_usage(usage, "gpt-5.6-luna", 0, None)
    [line] = session.channel.of("out")
    assert line["kind"] == "line"
    assert "in 10 (4 cached) | out 5" in line["text"]


def test_stream_output_events(session, monkeypatch):
    monkeypatch.setattr(ui, "_dirty", True)  # the terminal's rule would print here
    ui.write_reply_prefix()
    ui.write_delta("hi")
    ui.write_delta("")
    ui.write_dim("")
    ui.newline()
    ui.ensure_line_start()
    ui.rule()
    ui._raw("")
    ui._raw("x")
    assert session.channel.kinds() == ["reply", "delta", "break", "break", "out"]
    assert session.channel.of("out") == [{"kind": "raw", "text": "x"}]


def test_replies_reach_the_gui_as_raw_markdown(restore_minx, monkeypatch):
    monkeypatch.setattr(ui, "_color", True)  # a terminal's color; the GUI renders the markdown itself
    session = bridge.Session(Recorder())
    session.bind()
    cite = chr(0xE200) + "cite" + chr(0xE201)
    stream = [
        types.SimpleNamespace(type="response.reasoning_summary_text.delta", delta="plan"),
        types.SimpleNamespace(type="response.output_text.delta", delta="**bold** " + cite + "\x1b[2J"),
        types.SimpleNamespace(type="response.output_text.done"),
        types.SimpleNamespace(type="response.completed", response="final"),
    ]
    ctx = events.StreamContext(settings.Settings(stall_notice_seconds=0, show_reasoning=True))
    assert events.render_stream(stream, ctx) == "final"
    assert "".join(f["text"] for f in session.channel.of("delta")) == "**bold** [2J"
    assert session.channel.of("dim") == [{"kind": "reasoning", "text": "plan"}]


@pytest.mark.parametrize(
    ("shell_open", "event_type", "kind"),
    [
        (True, events.REASONING_DELTA, "shell"),
        (False, events.REASONING_DELTA, "reasoning"),
        (False, events.CODE_DELTA, "code"),
        (False, "response.output_text.delta", "dim"),
        (False, "", "dim"),
    ],
)
def test_dim_text_names_its_source(session, shell_open, event_type, kind):
    session.shell_open = shell_open
    session.event_type = event_type
    ui.write_dim("x")
    assert session.channel.of("dim") == [{"kind": kind, "text": "x"}]


def test_blocks_reveal_hidden_characters_for_review(session):
    ui.show_block("rm -rf x" + RLO + "\n", "shell\x1b")
    assert session.channel.of("block") == [{"title": "shell\\x1b", "body": "rm -rf x\\u202e\n"}]


def test_standing_answers_skip_the_gui(session):
    assert ui.confirm("run?", True) is True
    assert ui.confirm_shell("run?", True, True) == "background"
    assert ui.confirm_shell("run?", True, False) == "yes"
    assert "confirm" not in session.channel.kinds()
    assert [f["text"] for f in session.channel.of("out")] == [
        "run? [auto-approved]", "run? [auto-backgrounded]", "run? [auto-approved]",
    ]


def test_a_gate_waits_for_its_own_valid_answer(session):
    session.inbox.answers.put({"id": 99, "value": "yes"})
    session.inbox.answers.put({"id": 1, "value": "maybe"})
    session.inbox.answers.put({"id": 1, "value": "background"})
    assert ui.confirm_shell("run 1 shell command(s)?") == "background"
    assert session.channel.of("confirm") == [
        {"id": 1, "prompt": "run 1 shell command(s)?", "choices": ["yes", "background", "no"]}
    ]
    assert session.channel.of("confirm_end") == [{"id": 1, "value": "background"}]


def test_confirm_answers_true_only_for_yes(session):
    session.inbox.answers.put({"id": 1, "value": "no"})
    session.inbox.answers.put({"id": 2, "value": "yes"})
    session.inbox.answers.put({"id": 3, "value": "background"})
    session.inbox.answers.put({"id": 3, "value": "no"})
    assert ui.confirm("a?") is False
    assert ui.confirm("b?") is True
    assert ui.confirm("c?") is False
    assert session.channel.of("confirm")[0]["choices"] == ["yes", "no"]


def test_a_closed_gui_declines_every_later_gate(session):
    session.inbox.answers.put(bridge._EOF)
    assert ui.confirm("a?") is False
    assert ui.confirm_shell("b?") == "no"
    assert [f["value"] for f in session.channel.of("confirm_end")] == ["no", "no"]


def test_ctrl_c_at_a_gate_raises_and_closes_the_gate(session):
    class Interrupting:
        def get(self):
            raise KeyboardInterrupt

    session.inbox.answers = Interrupting()
    with pytest.raises(KeyboardInterrupt):
        ui.confirm("a?")
    assert session.channel.of("confirm_end") == [{"id": 1, "value": "interrupted"}]


def test_an_interrupt_as_a_frame_opens_still_closes_it(session):
    # Channel.emit holds SIGINT off while it writes, so one that lands then is raised with the event already out
    record = session.channel.emit

    def interrupted(event, **fields):
        record(event, **fields)
        if event in ("confirm", "shell_start"):
            raise KeyboardInterrupt

    session.channel.emit = interrupted
    with pytest.raises(KeyboardInterrupt):
        ui.confirm("a?")
    with pytest.raises(KeyboardInterrupt):
        session.run_live(lambda *_args: None)("ls", None)
    assert session.channel.kinds() == ["confirm", "confirm_end", "shell_start", "shell_end"]
    assert not session.shell_open


def test_citations_are_deduplicated_and_stripped(session):
    ui.print_citations([
        {"type": "url_citation", "url": "https://a\x1b", "title": "A" + RLO},
        {"type": "url_citation", "url": "https://a\x1b", "title": "again"},
        {"type": "url_citation", "url": ""},
        {"type": "url_citation", "url": "https://b"},
        {"type": "file_citation", "file_id": "f1", "filename": "x.pdf"},
        {"type": "container_file_citation", "file_id": "f2"},
        {"type": "other"},
    ])
    assert session.channel.of("citations") == [{
        "urls": [{"url": "https://a", "title": "A"}, {"url": "https://b", "title": "https://b"}],
        "files": ["x.pdf", "f2"],
    }]


def test_no_citations_send_nothing(session):
    ui.print_citations([{"type": "other"}])
    assert session.channel.events == []


def test_input_reports_idle_then_takes_a_line(session, monkeypatch):
    added: list[str] = []
    monkeypatch.setitem(sys.modules, "readline", types.SimpleNamespace(add_history=added.append))
    session.repl = make_repl()
    session.inbox.lines.put({"op": "line", "id": 7, "text": " hello ", "history": True})
    session.inbox.lines.put({"op": "line", "id": 8, "text": "/tool rm x auth", "history": False})
    session.inbox.lines.put({"op": "line", "id": 9, "text": "two\nlines ", "history": True})
    assert session.input("> ") == " hello "
    assert session.busy
    assert session.input() == "/tool rm x auth"
    assert session.input() == "two\nlines "
    assert session.channel.kinds() == ["idle", "busy", "idle", "busy", "idle", "busy"]
    first, second, _third = session.channel.of("idle")
    assert first["id"] is None
    assert second["id"] == 7
    assert first["state"]["model"] == settings.DEFAULT_MODEL
    assert session.channel.of("busy") == [{"id": 7}, {"id": 8}, {"id": 9}]
    # readline's history file keeps one line per entry, so a multi-line message stays out of it
    assert added == ["hello"]


@pytest.mark.parametrize("text", ["a\x00b", "half an emoji " + chr(0xD83D)])
def test_a_line_readline_cannot_hold_still_runs(session, monkeypatch, text):
    def add_history(entry):
        entry.encode()
        raise ValueError("embedded null character")

    monkeypatch.setitem(sys.modules, "readline", types.SimpleNamespace(add_history=add_history))
    session.repl = make_repl()
    session.inbox.lines.put({"op": "line", "id": 1, "text": text, "history": True})
    assert session.input() == text


def test_eof_ends_the_repl_and_stays_queued(session):
    session.repl = make_repl()
    session.inbox.lines.put(bridge._EOF)
    for _ in range(2):
        with pytest.raises(EOFError):
            session.input()
    assert not session.busy


def test_a_command_line_prompt_is_the_first_message(session):
    session.repl = make_repl()
    session.pending_prompts.append("from argv")
    assert session.input() == "from argv"
    assert session.channel.of("busy") == [{"id": None, "text": "from argv"}]


def test_the_snapshot_is_plain_json_without_secrets(session):
    session.repl = make_repl()
    s = session.repl.settings
    s.mcp_servers.append(settings.McpServer(label="x", url="https://x", authorization="secret"))
    s.enable_tool("code_interpreter")
    state = session.snapshot()
    assert "secret" not in json.dumps(state)
    assert state["mcp_servers"] == [
        {"label": "x", "url": "https://x", "require_approval": "always", "authorized": True}
    ]
    assert state["enabled_tools"] == [
        key for key in settings.TOOL_KEYS if key in settings.DEFAULT_ENABLED and key != "shell"
    ] + ["code_interpreter"]
    # the windows show the summary; a program books the numbers behind it
    assert state["usage"] == {
        "summary": session.repl.usage.summary(), "cost": 0.0, "unpriced": 0, "memory": memory.activity(),
    }
    assert "priced" not in state
    assert state["context_window"] == settings.window_for(settings.DEFAULT_MODEL)
    assert state["jobs"] == []


def test_model_written_text_reaches_the_snapshot_stripped(session, tmp_path):
    session.repl = make_repl()
    assert session.snapshot()["memory_digest"] is None  # the windows show their empty-digest text on None
    session.repl.settings.memory_digest = "- likes tea" + RLO + "\x1b[2J"
    job = jobs.start(["printf hi" + RLO], tmp_path)
    job.proc.wait()
    state = session.snapshot()
    assert state["memory_digest"] == "- likes tea[2J"
    assert state["jobs"][0]["commands"] == ["printf hi"]
    session.answer_query({"id": 1, "name": "jobs", "arg": None})
    session.answer_query({"id": 2, "name": "memory_digest", "arg": None})
    listed, digest = session.channel.of("result")
    assert listed["data"][0]["commands"] == ["printf hi"]
    assert digest == {"id": 2, "ok": True, "data": "- likes tea[2J"}
    assert session.repl.settings.memory_digest == "- likes tea" + RLO + "\x1b[2J"  # the request keeps its bytes


def test_a_core_fact_saved_in_the_background_is_in_the_digest_by_its_status_line(session, monkeypatch):
    # no idle follows that line, so both windows ask for the digest again when it arrives
    session.repl = make_repl()
    monkeypatch.setattr(memory, "_backend", types.SimpleNamespace(
        save=lambda content, core, replaces: "saved to core digest", digest=lambda: "- likes tea",
    ))
    memory.set_digest_listener(lambda text: setattr(session.repl.settings, "memory_digest", text))
    record = session.channel.emit

    def asking(event, **fields):
        record(event, **fields)
        if event == "out" and fields["text"].startswith("memory: "):
            session.answer_query({"id": 1, "name": "memory_digest", "arg": None})

    session.channel.emit = asking
    memory.save("likes tea", True, None)
    memory._writes[-1].join(WAIT_SECONDS)
    assert session.channel.of("result") == [{"id": 1, "ok": True, "data": "- likes tea"}]


def test_the_snapshot_is_asked_for_only_once_minx_has_started(session):
    with pytest.raises(AssertionError):
        session.snapshot()


def test_minx_repl_loop_runs_on_gui_lines(session, monkeypatch):
    repl = make_repl()
    session.repl = repl
    turns: list[list[dict]] = []

    def fake_turn(_repl, items):
        turns.append(items)
        if len(turns) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(engine, "run_turn", fake_turn)
    monkeypatch.setattr(engine, "maybe_auto_compact", lambda _repl: None)
    lines = ["first", "  ", "/effort low", "/nonsense", "second", "/exit", "never read"]
    for n, text in enumerate(lines, 1):
        session.inbox.lines.put({"op": "line", "id": n, "text": text})
    cli._repl_loop(repl)
    assert [items[0]["content"] for items in turns] == ["first", "second"]
    assert repl.settings.effort == "low"
    texts = [f["text"] for f in session.channel.of("out")]
    assert "effort = low" in texts
    assert "unknown command /nonsense; try /help" in texts
    assert "turn interrupted" in texts
    assert repl.transcript == [("you", "first"), ("you", "second")]
    assert [f["id"] for f in session.channel.of("idle")] == [None, 1, 2, 3, 4, 5]
    assert session.inbox.lines.get_nowait()["text"] == "never read"


def test_ctrl_c_while_idle_keeps_the_repl(session, monkeypatch):
    repl = make_repl()
    session.repl = repl

    class Lines:
        def __init__(self):
            self.calls = 0

        def get(self):
            self.calls += 1
            if self.calls == 1:
                raise KeyboardInterrupt
            return {"op": "line", "id": 1, "text": "/exit"}

    session.inbox.lines = Lines()
    cli._repl_loop(repl)
    assert session.inbox.lines.calls == 2
    # each prompt is preceded by ensure_line_start; the interrupt adds a newline
    assert session.channel.kinds() == ["break", "idle", "break", "break", "idle", "busy"]


def test_attachments_are_named_and_detachable(session, tmp_path):
    repl = make_repl()
    session.repl = repl
    for name in ("a b.txt", "c.png"):
        (tmp_path / name).write_bytes(b"x")
    commands.handle(repl, f"/attach {tmp_path / 'a b.txt'}")
    commands.handle(repl, f"/attach {tmp_path / 'missing.txt'}")
    commands.handle(repl, f"/attach {tmp_path / 'c.png'}")
    assert session.snapshot()["attachments"] == [str(tmp_path / "a b.txt"), str(tmp_path / "c.png")]
    commands.handle(repl, "/ui-detach 0")
    assert [part["type"] for part in repl.attachments] == ["input_image"]
    assert session.snapshot()["attachments"] == [str(tmp_path / "c.png")]
    commands.handle(repl, "/ui-detach 5")
    commands.handle(repl, "/ui-detach -1")
    commands.handle(repl, "/ui-detach x")
    assert len(repl.attachments) == 1
    texts = [f["text"] for f in session.channel.of("out")]
    assert texts[-3:] == [
        "no attachment '5'", "no attachment '-1'", "invalid literal for int() with base 10: 'x'",
    ]
    repl.attachments = []  # what the REPL does when the message goes out
    assert session.snapshot()["attachments"] == []
    commands.handle(repl, f"/attach {tmp_path / 'c.png'}")
    commands.handle(repl, "/ui-detach all")
    assert repl.attachments == []
    assert session.snapshot()["attachments"] == []


def test_stream_events_tag_dim_text_and_announce_images(session):
    ctx = types.SimpleNamespace(saved_images=[])

    def original(stream, context):
        for event in stream:
            ui.write_dim(event.type)
            if event.type == "image":
                context.saved_images.append("/out/img.png")
        return "final"

    stream = [types.SimpleNamespace(type=kind) for kind in (events.REASONING_DELTA, "image", events.CODE_DELTA)]
    assert session.render_stream(original)(stream, ctx) == "final"
    assert [(event, fields.get("kind")) for event, fields in session.channel.events] == [
        ("dim", "reasoning"), ("dim", "dim"), ("image", None), ("dim", "code"),
    ]
    assert session.channel.of("image") == [{"path": "/out/img.png"}]
    assert session.event_type == ""


def test_images_saved_before_a_stream_dies_are_still_shown(session):
    ctx = types.SimpleNamespace(saved_images=[])

    def original(stream, context):
        for _event in stream:
            context.saved_images.append("/out/a.png")
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        session.render_stream(original)([types.SimpleNamespace(type="x")], ctx)
    assert session.channel.of("image") == [{"path": "/out/a.png"}]
    assert session.event_type == ""


def test_shell_commands_are_framed(session):
    def original(cmd, timeout_s, capture_limit=None, cwd=None):
        ui.write_dim("out\n")
        return "out\n", "", {"type": "exit", "exit_code": 130}, True

    result = session.run_live(original)("ls\x1b", None, None, "out")
    assert result[3] is True
    assert session.channel.events == [
        ("shell_start", {"command": "ls"}),
        ("dim", {"kind": "shell", "text": "out\n"}),
        ("shell_end", {"outcome": {"type": "exit", "exit_code": 130}, "interrupted": True}),
    ]
    assert not session.shell_open


def test_a_command_that_cannot_start_still_closes_its_frame(session):
    def original(*_args):
        raise FileNotFoundError("no such directory")

    with pytest.raises(FileNotFoundError):
        session.run_live(original)("ls", None)
    assert session.channel.of("shell_end") == [{"outcome": {"type": "error"}, "interrupted": False}]
    assert not session.shell_open


def test_a_real_shell_command_is_framed_and_teed(session, tmp_path):
    result = executors._run_live("printf 'x\\n'; printf 'y' >&2", None, None, tmp_path)
    assert result == ("x\n", "y", {"type": "exit", "exit_code": 0}, False)
    kinds = session.channel.kinds()
    assert kinds[0] == "shell_start"
    assert kinds[-1] == "shell_end"
    teed = session.channel.of("dim")
    assert {f["kind"] for f in teed} == {"shell"}
    assert sorted("".join(f["text"] for f in teed)) == sorted("x\ny")


def test_prompt_switch_becomes_the_first_message(session):
    args = cli.parse_args(["--prompt", "hi", "--effort", "low"])
    assert args.prompt is None
    assert args.effort == "low"
    assert session.pending_prompts == ["hi"]
    assert cli.parse_args([]).prompt is None
    assert session.pending_prompts == ["hi"]


def test_a_blank_prompt_is_the_usage_error_it_is_in_the_terminal(session):
    # taken as the first message, it would be skipped as a blank line after a busy and a second idle, where --cli exits 2
    with pytest.raises(SystemExit) as exited:
        cli.main(["--prompt", "  "])
    assert exited.value.code == 2
    assert session.pending_prompts == []
    assert session.channel.of("out") == [{"kind": "error", "text": "--prompt needs a value; an empty one means nothing"}]


def test_the_banner_hands_over_the_session_and_shows_only_its_headline(session):
    repl = make_repl()
    info = ui.info
    cli.banner(repl)
    assert session.repl is repl
    [headline] = session.channel.of("out")
    assert headline["kind"] == "plain"
    assert headline["text"].startswith(f"minx {settings.DEFAULT_MODEL} · stateless")
    assert ui.info is info
    ui.info("later info still arrives")
    assert session.channel.of("out")[-1] == {"kind": "info", "text": "later info still arrives"}


def test_readline_history_reaches_the_composer(session, tmp_path, monkeypatch):
    history = {1: "a", 2: "", 3: "b"}
    fake = types.SimpleNamespace(get_current_history_length=lambda: 3, get_history_item=history.get)
    monkeypatch.setitem(sys.modules, "readline", fake)
    assert session.init_readline(lambda _settings: tmp_path / "history")(None) == tmp_path / "history"
    assert session.channel.of("history") == [{"items": ["a", "b"]}]
    session.channel.events.clear()
    assert session.init_readline(lambda _settings: None)(None) is None
    assert session.channel.events == []


def test_queries_answer_with_data_or_an_error(session):
    asked = [
        ("jobs", None), ("job_log", "999"), ("job_log", "x"), ("bogus", None), ("memory_list", None),
        ("memory_digest", None),
    ]
    for n, (name, arg) in enumerate(asked, 1):
        session.answer_query({"id": n, "name": name, "arg": arg})
    results = session.channel.of("result")
    assert results[0] == {"id": 1, "ok": True, "data": []}
    assert results[1] == {"id": 2, "ok": False, "data": "ValueError: no job '999'"}
    assert results[2]["ok"] is False
    assert results[3] == {"id": 4, "ok": False, "data": "ValueError: unknown query 'bogus'"}
    # asked before startup opened the store, neither may read as an empty memory
    assert results[4] == {"id": 5, "ok": False, "data": "the memory store is not open"}
    assert results[5] == {"id": 6, "ok": False, "data": "ValueError: minx is still starting"}


def test_memory_queries_strip_entries_and_answer_failures_as_failures(session, monkeypatch):
    monkeypatch.setattr(memory, "list_entries", lambda: ["id:1 [stamp · core] tea" + RLO + "\x1b[2J"])
    monkeypatch.setattr(memory, "tool_search", lambda query, max_results: f"1 hit for {query!r}: tea\x1b")
    session.answer_query({"id": 1, "name": "memory_list", "arg": None})
    session.answer_query({"id": 2, "name": "memory_search", "arg": "tea"})
    session.answer_query({"id": 3, "name": "memory_search", "arg": None})
    monkeypatch.setattr(memory, "list_entries", lambda: ["error: memory list failed: RuntimeError: x"])
    monkeypatch.setattr(memory, "tool_search", lambda query, max_results: "error: memory search failed: RuntimeError: y")
    session.answer_query({"id": 4, "name": "memory_list", "arg": None})
    session.answer_query({"id": 5, "name": "memory_search", "arg": "tea"})
    assert session.channel.of("result") == [
        {"id": 1, "ok": True, "data": ["id:1 [stamp · core] tea[2J"]},
        {"id": 2, "ok": True, "data": "1 hit for 'tea': tea"},
        {"id": 3, "ok": True, "data": "1 hit for '': tea"},
        {"id": 4, "ok": False, "data": "memory list failed: RuntimeError: x"},
        {"id": 5, "ok": False, "data": "memory search failed: RuntimeError: y"},
    ]


def test_job_queries_read_minx_registry(session, tmp_path):
    job = jobs.start(["printf hi"], tmp_path)
    job.proc.wait()
    session.answer_query({"id": 1, "name": "job_log", "arg": job.id})
    session.answer_query({"id": 2, "name": "jobs", "arg": None})
    log, listing = session.channel.of("result")
    assert log == {"id": 1, "ok": True, "data": "hi"}
    assert listing["data"][0]["id"] == job.id
    assert listing["data"][0]["commands"] == ["printf hi"]
    assert listing["data"][0]["log"] == str(job.log_path)


def test_a_job_with_processes_left_behind_is_listed_as_running(tmp_path, monkeypatch):
    # a trailing & ends the shell and leaves its child in the job's process group; the windows show Stop for a running job
    finished = threading.Event()
    monkeypatch.setattr(ui, "status", lambda _msg: finished.set())  # the reaper's last act
    job = jobs.start(["sleep 30 &"], tmp_path)
    try:
        assert finished.wait(WAIT_SECONDS)
        [listed] = bridge.Session.job_list()
        assert job.exit_code == 0
        assert listed["running"] is True
        assert "processes still running" in listed["status"]
    finally:
        try:
            os.killpg(job.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def test_the_channel_writes_whole_lines_and_outlives_its_reader():
    read_end, write_end = os.pipe()
    channel = bridge.Channel(write_end)
    channel.emit("delta", text="é" + chr(0xD800))
    data = os.read(read_end, 4096)
    assert data.endswith(b"\n")
    assert json.loads(data) == {"ev": "delta", "text": "é?"}
    os.close(read_end)
    channel.emit("delta", text="lost")
    channel.emit("delta", text="lost")
    os.close(write_end)


def test_an_interrupt_as_the_block_returns_still_leaves_sigint_unblocked(monkeypatch):
    # blocked for good, SIGINT could never break the main thread's wait again: Stop and a closing window would hang the turn
    read_end, write_end = os.pipe()
    channel = bridge.Channel(write_end)
    real = signal.pthread_sigmask

    def interrupted_as_it_returns(how, mask):
        result = real(how, mask)
        if how == signal.SIG_BLOCK:
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(signal, "pthread_sigmask", interrupted_as_it_returns)
    try:
        with pytest.raises(KeyboardInterrupt):
            channel.emit("delta", text="x")
        blocked = signal.SIGINT in real(signal.SIG_BLOCK, [])
    finally:
        real(signal.SIG_UNBLOCK, {signal.SIGINT})
        os.close(read_end)
        os.close(write_end)
    assert not blocked


def test_the_inbox_routes_requests_and_ends_every_queue(monkeypatch):
    read_end, write_end = os.pipe()
    session = bridge.Session(Recorder())
    inbox = bridge.Inbox(read_end, session)
    served = threading.Event()
    seen: list[dict] = []
    interrupts: list[dict] = []

    def serve(message):
        seen.append(message)
        served.set()

    monkeypatch.setattr(session, "answer_query", serve)
    monkeypatch.setattr(session, "interrupt", interrupts.append)
    os.write(write_end, (
        b'{"op":"line","id":1,"text":"x"}\nnot json\n[1]\n'
        b'{"op":"answer","id":2,"value":"yes"}\n{"op":"query","id":3,"name":"jobs"}\n{"op":"other"}\n'
        b'{"op":"result","id":4,"output":"done"}\n{"op":"interrupt","id":1}\n'
    ))
    os.close(write_end)
    inbox._run()
    assert served.wait(WAIT_SECONDS)
    assert inbox.lines.get_nowait()["id"] == 1
    assert inbox.lines.get_nowait() is bridge._EOF
    assert inbox.answers.get_nowait()["id"] == 2
    assert inbox.answers.get_nowait() is bridge._EOF
    assert inbox.results.get_nowait() == {"op": "result", "id": 4, "output": "done"}
    assert inbox.results.get_nowait() is bridge._EOF
    assert seen == [{"op": "query", "id": 3, "name": "jobs"}]
    assert interrupts == [{"op": "interrupt", "id": 1}]  # served on arrival, as the main thread may be busy
    assert session.closing


def test_a_gui_leaving_mid_turn_interrupts_the_turn():
    read_end, write_end = os.pipe()
    os.close(write_end)
    session = bridge.Session(Recorder())
    session.busy = True
    received = threading.Event()
    previous = signal.signal(signal.SIGINT, lambda *_args: received.set())
    try:
        bridge.Inbox(read_end, session)._run()
        assert received.wait(WAIT_SECONDS)
    finally:
        signal.signal(signal.SIGINT, previous)


def test_the_interrupt_for_a_closed_gui_goes_to_the_main_thread(monkeypatch):
    # a process-wide kill lets the kernel pick any thread, and only the main thread's own signal breaks its blocking wait
    read_end, write_end = os.pipe()
    os.close(write_end)
    session = bridge.Session(Recorder())
    session.busy = True
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(signal, "pthread_kill", lambda thread, sig: sent.append((thread, sig)))
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
    reader = threading.Thread(target=bridge.Inbox(read_end, session)._run)
    reader.start()
    reader.join(WAIT_SECONDS)
    assert not reader.is_alive()
    assert sent == [(threading.main_thread().ident, signal.SIGINT)]


def test_a_client_closing_after_exit_leaves_the_flush_alone(session, monkeypatch):
    # a program sends /exit and closes at once; a SIGINT then lands in memory.flush and abandons the writes it waits for
    sent: list[int] = []
    monkeypatch.setattr(signal, "pthread_kill", lambda thread, sig: sent.append(sig))
    session.repl = make_repl()
    session.inbox.lines.put({"op": "line", "id": 1, "text": "/exit"})
    cli._repl_loop(session.repl)
    session.close()
    assert session.closing
    assert sent == []


def test_a_request_that_breaks_its_reader_is_skipped_and_the_end_still_arrives(capsys):
    read_end, write_end = os.pipe()
    session = bridge.Session(Recorder())
    inbox = bridge.Inbox(read_end, session)
    reader = threading.Thread(target=inbox._run)
    reader.start()
    # nesting past the parser's stack raises RecursionError, which a reader catching only ValueError dies of
    with os.fdopen(write_end, "wb") as stream:
        stream.write(b"[" * 200_000 + b"\n")
        stream.write(b'{"op":"line","id":2,"text":"after"}\n')
    reader.join(WAIT_SECONDS)
    assert not reader.is_alive()
    assert inbox.lines.get_nowait()["id"] == 2
    assert inbox.lines.get_nowait() is bridge._EOF
    assert inbox.answers.get_nowait() is bridge._EOF
    assert session.closing
    assert "request skipped (RecursionError" in capsys.readouterr().err


def test_the_turn_guards_pass_through_until_the_gui_closes(session):
    assert engine.build_request.__qualname__ == "Session.guard.<locals>.run"
    assert executors._execute.__qualname__ == "Session.guard.<locals>.run"
    assert engine.run_turn.__qualname__ == "Session.interruptible.<locals>.run"
    assert engine.maybe_auto_compact.__qualname__ == "Session.interruptible.<locals>.run"
    seen: list = []
    guarded = session.guard(lambda *args, **kwargs: seen.append((args, kwargs)) or "built")
    skipped = session.unless_ended(lambda *args: seen.append(args))
    assert guarded(1, x=2) == "built"
    session.closing = True
    with pytest.raises(KeyboardInterrupt):
        guarded(3)
    skipped("while closing")
    assert seen == [((1,), {"x": 2})]
    session.closing = False
    skipped("idle")
    assert seen[-1] == ("idle",)
    session._begin(1)
    session.interrupt({"op": "interrupt", "id": 1})
    skipped("a compaction nobody could stop: the request's one interrupt is spent")
    assert seen[-1] == ("idle",)


class FakeCall:
    type = "function_call"
    name = "get_local_time"
    arguments = '{"timezone": null}'
    call_id = "call-1"

    def model_dump(self, **_kwargs) -> dict:
        return {"type": self.type, "name": self.name, "arguments": self.arguments, "call_id": self.call_id}


class FakeResponse:
    status = "completed"
    output_text = ""
    usage = None

    def __init__(self, output: list) -> None:
        self.output = output


def test_a_closed_gui_ends_the_turn_before_another_tool_runs(session, monkeypatch):
    repl = make_repl()
    requests: list[dict] = []

    def create(**request):
        requests.append(request)
        session.closing = True  # the GUI closes while the model answers
        return [types.SimpleNamespace(type="response.completed", response=FakeResponse([FakeCall()]))]

    repl.client = types.SimpleNamespace(responses=types.SimpleNamespace(create=create))
    ran: list = []
    monkeypatch.setattr(builtin_tools, "call_function", lambda *args: ran.append(args) or "noon")
    engine.run_turn(repl, [{"role": "user", "content": "time?"}])
    assert len(requests) == 1
    assert ran == []
    history = repl.state.history
    assert [item.get("type") for item in history] == [None, "function_call", "function_call_output"]
    assert history[-1]["output"] == executors._INTERRUPT_NOTE
    assert "interrupted" in [f["text"] for f in session.channel.of("out")]


def test_an_open_gui_lets_the_same_turn_run_its_tool(session, monkeypatch):
    repl = make_repl()
    outputs = [[FakeCall()], []]
    requests: list[dict] = []

    def create(**request):
        requests.append(request)
        return [types.SimpleNamespace(type="response.completed", response=FakeResponse(outputs[len(requests) - 1]))]

    repl.client = types.SimpleNamespace(responses=types.SimpleNamespace(create=create))
    ran: list = []
    monkeypatch.setattr(builtin_tools, "call_function", lambda *args: ran.append(args) or "noon")
    engine.run_turn(repl, [{"role": "user", "content": "time?"}])
    assert len(requests) == 2
    assert ran == [("get_local_time", '{"timezone": null}')]
    assert repl.state.history[-1] == {"type": "function_call_output", "call_id": "call-1", "output": "noon"}


def test_hello_carries_minx_vocabularies():
    data = json.loads(json.dumps(bridge.hello()))
    assert data["vocab"]["tool_keys"] == list(settings.TOOL_KEYS)
    assert data["vocab"]["effort"] == list(settings.EFFORTS)
    assert data["vocab"]["mcp_approval"] == list(settings.MCP_APPROVALS)
    assert data["default_model"] == settings.DEFAULT_MODEL
    assert data["default_instructions"] == settings.DEFAULT_INSTRUCTIONS
    assert data["models"] == list(settings.PRICES)


def test_main_says_hello_binds_and_runs_minx(restore_minx, monkeypatch):
    request_r, request_w = os.pipe()
    event_r, event_w = os.pipe()
    os.close(request_w)
    seen: list[list[str]] = []

    def fake_main(argv):
        seen.append(argv)
        ui.status("bound")
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "main", fake_main)
    monkeypatch.setattr(sys, "argv", ["-c", str(request_r), str(event_w), "--effort", "low"])
    previous = signal.getsignal(signal.SIGINT)
    try:
        with pytest.raises(SystemExit) as exited:
            bridge.main()
        installed = signal.getsignal(signal.SIGINT)
    finally:
        signal.signal(signal.SIGINT, previous)
    assert getattr(installed, "__func__", None) is bridge.Session.on_sigint
    assert exited.value.code == executors.SIGINT_EXIT == 128 + signal.SIGINT
    assert seen == [["--effort", "low"]]
    assert not os.get_inheritable(event_w)
    os.close(event_w)
    with os.fdopen(event_r, "rb") as stream:
        received = [json.loads(line) for line in stream]
    assert received[0]["ev"] == "hello"
    assert received[1] == {"ev": "out", "kind": "status", "text": "bound"}


PERFORM = {
    "type": "function", "name": "perform", "description": "Act.", "strict": True,
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
}


def test_a_tool_call_is_announced_with_its_family_as_it_starts(session):
    ctx = events.StreamContext(settings.Settings(stall_notice_seconds=0, client_tools=[PERFORM]))
    items = [
        types.SimpleNamespace(type="message"),
        types.SimpleNamespace(type="function_call", name="perform"),
        types.SimpleNamespace(type="web_search_call"),
    ]
    events.render_stream([types.SimpleNamespace(type="response.output_item.added", item=item) for item in items], ctx)
    assert session.channel.of("tool") == [{"name": "perform", "kind": "client"}, {"name": "web_search", "kind": "hosted"}]
    # the typed event stands beside the status line the windows show, never in its place
    assert "function call: perform" in [f["text"] for f in session.channel.of("out")]


def test_a_client_tool_call_waits_for_the_result_with_its_own_id(session):
    session.inbox.results.put({"op": "result", "id": 99, "output": "for another call"})
    session.inbox.results.put({"op": "result", "id": 1, "output": [{"type": "input_text", "text": "done"}]})
    assert clienttools.ask("perform", {"move": "wave"}) == [{"type": "input_text", "text": "done"}]
    assert session.channel.of("call") == [{"id": 1, "name": "perform", "arguments": {"move": "wave"}}]
    session.inbox.results.put(bridge._EOF)
    with pytest.raises(KeyboardInterrupt):  # a client gone ends the turn as Ctrl+C would
        clienttools.ask("perform", {})
    assert session.channel.of("call")[-1]["id"] == 2


def test_an_interrupt_names_the_running_request_or_does_nothing(session, monkeypatch):
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(signal, "pthread_kill", lambda thread, sig: sent.append((thread, sig)))
    session.interrupt({"op": "interrupt", "id": 1})  # nothing runs yet
    session._begin(1)
    session._armed = True
    session.interrupt({"op": "interrupt", "id": 2})  # another request
    session.interrupt({"op": "interrupt", "id": None})
    session.interrupt({"op": "interrupt"})
    assert not session._stopped and sent == []
    session.interrupt({"op": "interrupt", "id": 1})
    session.interrupt({"op": "interrupt", "id": 1})  # a second would land where the first is being handled
    assert session._stopped
    assert sent == [(threading.main_thread().ident, signal.SIGINT)]


def test_an_interrupt_before_the_turn_starts_ends_it_at_its_first_step(session, monkeypatch):
    sent: list[int] = []
    monkeypatch.setattr(signal, "pthread_kill", lambda thread, sig: sent.append(sig))
    session._begin(3)
    session.interrupt({"op": "interrupt", "id": 3})
    assert sent == []  # outside a turn step a SIGINT would land where nothing handles it
    assert engine.build_request(settings.Settings(), [])["store"] is False  # a slash command's request, /tokens, runs on
    session._armed = True  # the turn starts
    for guarded in (lambda: engine.build_request(settings.Settings(), []), lambda: executors._execute(FakeCall(), settings.Settings())):
        with pytest.raises(KeyboardInterrupt):
            guarded()
    session._begin(4)  # the next request starts clean
    assert engine.build_request(settings.Settings(), [])["store"] is False


def test_a_signalled_interrupt_lands_only_inside_its_own_turn_step(session):
    session._begin(5)
    with pytest.raises(KeyboardInterrupt):
        session.on_sigint(signal.SIGINT, None)  # Ctrl+C or a window's Stop, as ever
    session._signalled, session._armed = 5, False
    session.on_sigint(signal.SIGINT, None)  # its step ended before it landed: dropped, so no second idle follows
    assert session._signalled is None
    session._signalled, session._armed = 5, True
    with pytest.raises(KeyboardInterrupt):
        session.on_sigint(signal.SIGINT, None)
    session._begin(6)
    session._signalled = 5
    session.on_sigint(signal.SIGINT, None)  # one still in flight never ends the next request's turn
    assert session._signalled is None


def test_an_interrupt_breaks_a_blocked_turn_with_one_idle_and_the_repl_alive(restore_minx, monkeypatch):
    reached = threading.Event()

    def blocked_turn(_repl, _items):
        reached.set()
        if not threading.Event().wait(WAIT_SECONDS):  # a stream read with nothing arriving
            raise AssertionError("the interrupt never broke the wait")

    monkeypatch.setattr(engine, "run_turn", blocked_turn)
    monkeypatch.setattr(engine, "maybe_auto_compact", lambda _repl: None)
    session = bridge.Session(Recorder())
    session.inbox = bridge.Inbox(-1, session)
    session.bind()
    session.repl = make_repl()

    def client():
        if reached.wait(WAIT_SECONDS):
            session.interrupt({"op": "interrupt", "id": 1})

    previous = signal.signal(signal.SIGINT, session.on_sigint)
    talker = threading.Thread(target=client, daemon=True)
    talker.start()
    session.inbox.lines.put({"op": "line", "id": 1, "text": "wave"})
    session.inbox.lines.put({"op": "line", "id": 2, "text": "/exit"})
    try:
        cli._repl_loop(session.repl)
    finally:
        signal.signal(signal.SIGINT, previous)
    talker.join(WAIT_SECONDS)
    assert [f["id"] for f in session.channel.of("idle")] == [None, 1]
    assert "turn interrupted" in [f["text"] for f in session.channel.of("out")]
    assert session.channel.of("busy") == [{"id": 1}, {"id": 2}]


def test_the_idle_usage_carries_the_cost_the_unpriced_calls_and_memorys_calls(session, monkeypatch):
    session.repl = make_repl()
    usage = session.repl.usage
    priced = types.SimpleNamespace(
        input_tokens=1_000, output_tokens=100,
        input_tokens_details=types.SimpleNamespace(cached_tokens=0),
        output_tokens_details=types.SimpleNamespace(reasoning_tokens=0),
    )
    usage.add(priced, settings.DEFAULT_MODEL, 0, 0)
    usage.add(None, settings.DEFAULT_MODEL, 0, 0)
    monkeypatch.setattr(memory, "_backend", types.SimpleNamespace(user_id="u1", searches=2, saves=1, extractions=3))
    state = json.loads(json.dumps(session.snapshot()))
    assert state["usage"]["cost"] == usage.cost > 0  # every digit, where the summary keeps four places
    assert state["usage"]["unpriced"] == 1
    assert state["usage"]["memory"] == memory.activity()
    assert (state["usage"]["memory"]["searches"], state["usage"]["memory"]["extractions"]) == (2, 3)
