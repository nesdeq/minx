"""Local-work dispatch, the security boundary: gates and their declines, live shell, budgets, atomic patches, MCP shapes."""

import os
import signal
from pathlib import Path
from types import SimpleNamespace

import pytest

from minx import ui
from minx.settings import Settings
from minx.tools import executors, jobs


def _shell_item(commands, timeout_ms=None, max_output_length=None, call_id="s1"):
    action = SimpleNamespace(
        commands=list(commands), timeout_ms=timeout_ms, max_output_length=max_output_length
    )
    return SimpleNamespace(type="shell_call", call_id=call_id, action=action)


def _patch_item(op_type, path, diff="", call_id="p1"):
    op = SimpleNamespace(type=op_type, path=str(path), diff=diff)
    return SimpleNamespace(type="apply_patch_call", call_id=call_id, operation=op)


def _settings(tmp_path, **overrides):
    """Settings whose output folder is the test's, since commands run in it."""
    settings = Settings()
    settings.out_dir = tmp_path / "out"
    for key, value in overrides.items():
        setattr(settings, key, value)
    return settings


# -- dispatch ---------------------------------------------------------------


def test_collect_work_filters_local_types():
    items = [
        SimpleNamespace(type="message"),
        SimpleNamespace(type="function_call"),
        SimpleNamespace(type="web_search_call"),
        SimpleNamespace(type="shell_call"),
        SimpleNamespace(type="mcp_approval_request"),
    ]
    work = executors.collect_work(SimpleNamespace(output=items))
    assert [w.type for w in work] == ["function_call", "shell_call", "mcp_approval_request"]


def test_ephemeral_call_ids_targets_fetch_news_only():
    work = [
        SimpleNamespace(type="function_call", name="fetch_news", call_id="c1"),
        SimpleNamespace(type="function_call", name="read_file", call_id="c2"),
        SimpleNamespace(type="shell_call", call_id="c3"),  # no .name; must not raise
    ]
    assert executors.ephemeral_call_ids(work, Settings()) == {"c1"}


def test_execute_unknown_type_raises():
    with pytest.raises(ValueError):
        executors._execute(SimpleNamespace(type="alien_call"), Settings())


def test_execute_all_appends_each_output_as_it_finishes(monkeypatch):
    # the list the turn preserves on Ctrl+C must already hold every call that finished
    done: list[dict] = []
    held: list[int] = []

    def execute(item, settings):
        held.append(len(done))
        if item.call_id == "c3":
            raise KeyboardInterrupt
        return {"type": "function_call_output", "call_id": item.call_id, "output": "ok"}

    monkeypatch.setattr(executors, "_execute", execute)
    work = [SimpleNamespace(type="function_call", call_id=c) for c in ("c1", "c2", "c3")]
    with pytest.raises(KeyboardInterrupt):
        executors.execute_all(work, Settings(), done)
    assert [o["call_id"] for o in done] == ["c1", "c2"]
    assert held == [0, 1, 2]


def test_a_crashed_executor_answers_in_its_call_types_shape(monkeypatch, capsys):
    def crash(item, settings):
        raise RuntimeError("bug")

    monkeypatch.setattr(executors, "_execute", crash)
    work = [
        SimpleNamespace(type="function_call", call_id="f1"),
        SimpleNamespace(type="custom_tool_call", call_id="k1"),
        SimpleNamespace(type="shell_call", call_id="s1"),
        SimpleNamespace(type="apply_patch_call", call_id="a1"),
        SimpleNamespace(type="mcp_approval_request", id="m1"),
    ]
    done: list[dict] = []
    executors.execute_all(work, Settings(), done)
    note = "error: RuntimeError: bug"
    assert done == [
        {"type": "function_call_output", "call_id": "f1", "output": note},
        {"type": "custom_tool_call_output", "call_id": "k1", "output": note},
        {"type": "shell_call_output", "call_id": "s1",
         "output": [{"stdout": "", "stderr": note, "outcome": {"type": "exit", "exit_code": 1}}]},
        {"type": "apply_patch_call_output", "call_id": "a1", "status": "failed", "output": note},
        {"type": "mcp_approval_response", "approval_request_id": "m1", "approve": False, "reason": note},
    ]
    assert capsys.readouterr().out.count("failed: RuntimeError: bug") == 5


def test_an_output_holding_half_a_character_joins_the_turn_with_it_marked(monkeypatch):
    # the SDK encodes each request as UTF-8, so one kept as it is would fail this request and every later one
    from minx.tools import clienttools

    monkeypatch.setattr(clienttools, "ask", lambda name, args: [{"type": "input_text", "text": "half \ud83d"}])
    done: list[dict] = []
    call = SimpleNamespace(type="function_call", call_id="c1", name="look", arguments="{}")
    executors.execute_all([call], Settings(client_tools=[{"name": "look"}]), done)
    assert done == [{"type": "function_call_output", "call_id": "c1", "output": [{"type": "input_text", "text": "half ?"}]}]


def test_function_call_output_shape():
    item = SimpleNamespace(
        type="function_call", call_id="c9", name="get_local_time",
        arguments='{"timezone": null}',
    )
    result = executors._function_call(item, Settings())
    assert result["type"] == "function_call_output"
    assert result["call_id"] == "c9"
    assert not result["output"].startswith("error:")


def _memory_call(name, arguments):
    return SimpleNamespace(type="function_call", call_id="m1", name=name,
                           arguments=arguments)


def test_search_memory_error_displays_as_failure_not_zero_hits(monkeypatch, capsys):
    from minx.tools import builtin_tools
    monkeypatch.setitem(
        builtin_tools._HANDLERS, "search_memory",
        lambda args: "error: memory search failed: RuntimeError: boom",
    )
    executors._function_call(_memory_call("search_memory", '{"query": "x", "max_results": null}'), Settings())
    out = capsys.readouterr().out
    assert "memory search failed" in out
    assert "0 hit(s)" not in out  # a failure must never masquerade as empty


def test_search_memory_hit_count_and_empty_states(monkeypatch, capsys):
    from minx import memory
    from minx.tools import builtin_tools
    outputs = iter(["[a] one\n[b] two", memory.NO_MATCHES, memory.NO_MEMORIES])
    monkeypatch.setitem(
        builtin_tools._HANDLERS, "search_memory", lambda args: next(outputs)
    )
    for _ in range(3):
        executors._function_call(_memory_call("search_memory", '{"query": "x", "max_results": null}'), Settings())
    out = capsys.readouterr().out
    assert "memory: 2 hit(s)" in out
    assert out.count("memory: 0 hit(s)") == 2


def test_save_memory_reports_result_and_failures(monkeypatch, capsys):
    from minx.tools import builtin_tools
    outputs = iter(["saved to core digest, replacing 1 outdated entry",
                    "error: memory save failed: RuntimeError: boom"])
    monkeypatch.setitem(
        builtin_tools._HANDLERS, "save_memory", lambda args: next(outputs)
    )
    args = '{"content": "x", "core": true, "replaces": "old"}'
    executors._function_call(_memory_call("save_memory", args), Settings())
    executors._function_call(_memory_call("save_memory", args), Settings())
    out = capsys.readouterr().out
    assert "replacing 1 outdated entry" in out
    assert "memory save failed" in out
    assert "(replaces: old)" in out  # the status label shows the supersession


def test_interrupted_outputs_answer_every_dangling_call_type():
    items = [
        {"role": "user", "content": "hi"},
        {"type": "function_call", "call_id": "f1", "name": "x", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "f1", "output": "done"},
        {"type": "function_call", "call_id": "f2", "name": "y", "arguments": "{}"},
        {"type": "custom_tool_call", "call_id": "p1", "name": "run_python", "input": ""},
        {"type": "shell_call", "call_id": "s1", "action": {"commands": ["ls"]}},
        {"type": "apply_patch_call", "call_id": "a1", "operation": {}},
        {"type": "mcp_approval_request", "id": "m1", "server_label": "lab",
         "name": "t", "arguments": "{}"},
        {"type": "mcp_approval_response", "approval_request_id": "m0", "approve": True},
    ]
    stubs = executors.interrupted_outputs(items)
    by = {(s.get("call_id") or s.get("approval_request_id")): s for s in stubs}
    assert set(by) == {"f2", "p1", "s1", "a1", "m1"}  # f1 answered, m0 approved
    assert by["f2"]["type"] == "function_call_output"
    assert "interrupted" in by["f2"]["output"]
    assert by["p1"]["type"] == "custom_tool_call_output"
    assert by["s1"]["output"][0]["outcome"] == {"type": "exit", "exit_code": 130}
    assert by["a1"]["type"] == "apply_patch_call_output" and by["a1"]["status"] == "failed"
    assert by["m1"]["approve"] is False and "interrupted" in by["m1"]["reason"]


def test_interrupted_outputs_pairs_by_type_not_bare_call_id():
    # an output answers only a call of its own type, so a call_id shared across kinds cannot cross-answer
    items = [
        {"type": "function_call", "call_id": "X", "name": "f", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "X", "output": "done"},
        {"type": "shell_call", "call_id": "X", "action": {"commands": ["ls"]}},
    ]
    stubs = executors.interrupted_outputs(items)
    assert [s["type"] for s in stubs] == ["shell_call_output"]
    assert stubs[0]["call_id"] == "X"


def test_interrupted_outputs_empty_when_nothing_dangles():
    items = [
        {"type": "function_call", "call_id": "f1", "name": "x", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "f1", "output": "x"},
        {"role": "assistant", "content": "text"},
    ]
    assert executors.interrupted_outputs(items) == []


def test_a_withheld_output_keeps_its_call_its_caller_and_how_it_ended():
    caller = {"type": "program", "caller_id": "prog_1"}
    exit_3 = {"type": "exit", "exit_code": 3}
    note = executors.WITHHELD
    for item, left in (
        ({"type": "function_call_output", "call_id": "f1", "output": [{"type": "input_image"}], "caller": caller},
         {"type": "function_call_output", "call_id": "f1", "output": note, "caller": caller}),
        ({"type": "custom_tool_call_output", "call_id": "k1", "output": "big"},
         {"type": "custom_tool_call_output", "call_id": "k1", "output": note}),
        ({"type": "shell_call_output", "call_id": "s1", "output": [{"stdout": "big", "stderr": "big", "outcome": exit_3}]},
         {"type": "shell_call_output", "call_id": "s1", "output": [{"stdout": note, "stderr": "", "outcome": exit_3}]}),
    ):
        given = dict(item)
        assert executors.withheld(item) == left
        assert item == given  # the history's own item is not written to
    # a patch that was applied must not read as anything else, and a message holds no tool's output
    for item in ({"type": "apply_patch_call_output", "call_id": "a1", "status": "completed", "output": "applied"},
                 {"type": "mcp_approval_response", "approval_request_id": "m1", "approve": True},
                 {"role": "user", "content": "hi"}):
        assert executors.withheld(item) == item


# -- truncation budget ------------------------------------------------------


def test_truncate_pair_budget():
    assert executors._truncate_pair("out", "err", None) == ("out", "err")
    assert executors._truncate_pair("out", "err", 6) == ("out", "err")
    assert executors._truncate_pair("abcdef", "xyz", 4) == ("abcd", "")
    assert executors._truncate_pair("ab", "xyz", 4) == ("ab", "xy")
    assert executors._truncate_pair("ab", "xyz", 0) == ("", "")
    assert executors._truncate_pair("ab", "xyz", -3) == ("", "")  # never end-slices


# -- shell ------------------------------------------------------------------


def test_shell_decline_reports_why(monkeypatch):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "no")
    result = executors._shell_call(_shell_item(["echo hi"]), Settings())
    assert result["type"] == "shell_call_output" and result["call_id"] == "s1"
    entry = result["output"][0]
    assert entry["stderr"] == "user declined execution"
    assert entry["outcome"] == {"type": "exit", "exit_code": 1}


def test_shell_runs_commands_and_reports_exits(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(
        _shell_item(["echo out", "printf err >&2; exit 3"]), _settings(tmp_path)
    )
    first, second = result["output"]
    assert first["stdout"] == "out\n" and first["outcome"]["exit_code"] == 0
    assert second["stderr"] == "err" and second["outcome"]["exit_code"] == 3


def test_shell_runs_in_the_output_folder(monkeypatch, tmp_path):
    # a relative path lands in the day's output folder, which is created when it does not exist yet
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    settings = _settings(tmp_path)
    assert not settings.out_dir.exists()
    result = executors._shell_call(_shell_item(["touch marker", "pwd"]), settings)
    assert (settings.out_dir / "marker").exists()
    assert Path(result["output"][1]["stdout"].strip()).resolve() == settings.out_dir.resolve()


def test_shell_auto_yes_skips_the_gate(capsys, tmp_path):
    settings = _settings(tmp_path, yes=True)
    result = executors._shell_call(_shell_item(["echo auto"]), settings)
    assert result["output"][0]["stdout"] == "auto\n"
    assert "[auto-approved]" in capsys.readouterr().out


def test_shell_deadline_times_out_and_skips_rest(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(
        _shell_item(["sleep 5", "echo nope"], timeout_ms=200), _settings(tmp_path)
    )
    first, second = result["output"]
    assert first["outcome"] == {"type": "timeout"}
    assert second["outcome"] == {"type": "timeout"}
    assert second["stdout"] == ""  # never ran; the deadline had passed


def test_shell_output_budget_applies_per_command(monkeypatch, tmp_path):
    # max_output_length is per command, not a pool: a later command must not be starved by an earlier one
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(
        _shell_item(["printf abcdefgh", "printf xyz"], max_output_length=5), _settings(tmp_path)
    )
    first, second = result["output"]
    assert first["stdout"] == "abcde"
    assert second["stdout"] == "xyz"  # its own budget, untouched by the first
    assert result["max_output_length"] == 5  # echoed back per the API contract


def test_shell_zero_timeout_is_a_bound_not_an_absence(monkeypatch, tmp_path):
    # 0 means "no time", as max_output_length=0 means "no output"; a falsy check would run it unbounded
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(_shell_item(["sleep 5"], timeout_ms=0), _settings(tmp_path))
    assert result["output"][0]["outcome"] == {"type": "timeout"}


def test_shell_background_hands_off_to_jobs(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "background")
    started = {}

    def fake_start(commands, out_dir):
        started["args"] = (commands, out_dir)
        return SimpleNamespace(id=42, log_path=tmp_path / "job-42.log")

    monkeypatch.setattr(jobs, "start", fake_start)
    settings = Settings()
    settings.out_dir = tmp_path
    result = executors._shell_call(_shell_item(["a", "b"]), settings)
    assert started["args"] == (["a", "b"], tmp_path)
    first, second = result["output"]
    assert "job 42" in first["stdout"] and second["stdout"] == ""
    assert all(e["outcome"]["exit_code"] == 0 for e in result["output"])


def test_shell_auto_background_skips_the_gate(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    started = {}

    def fake_start(commands, out_dir):
        started["args"] = (commands, out_dir)
        return SimpleNamespace(id=7, log_path=tmp_path / "job-7.log")

    monkeypatch.setattr(jobs, "start", fake_start)
    settings = Settings()
    settings.out_dir = tmp_path
    settings.auto = True
    settings.yes = True  # --yes and --auto together: the narrower answer wins at this gate
    result = executors._shell_call(_shell_item(["echo hi"]), settings)
    assert started["args"] == (["echo hi"], tmp_path)
    assert "job 7" in result["output"][0]["stdout"]
    assert "[auto-backgrounded]" in capsys.readouterr().out


def test_the_tee_drops_escapes_and_keeps_carriage_returns_while_the_capture_stays_raw(monkeypatch, tmp_path):
    # a scroll region or a cursor move printed by the command would hide the next gate's body; the model still gets the bytes
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    shown: list[str] = []
    monkeypatch.setattr(ui, "write_dim", shown.append)
    cmd = r"printf '\033[1;1r\033]52;c;aGk=\007load 50%%\rload 100%%\n'"
    result = executors._shell_call(_shell_item([cmd]), _settings(tmp_path))
    assert "".join(shown) == "load 50%\rload 100%\n"
    assert result["output"][0]["stdout"] == "\x1b[1;1r\x1b]52;c;aGk=\x07load 50%\rload 100%\n"


def test_capture_is_bounded_by_the_models_own_limit_not_the_tee(monkeypatch, tmp_path):
    # the only ceiling is max_output_length; with none set the model asked for everything
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    cmd = "printf 'aaaaaaaaaaaaaaaaaaaa\\nbbbb\\n'"
    settings = _settings(tmp_path)
    capped = executors._shell_call(_shell_item([cmd], max_output_length=10), settings)
    assert capped["output"][0]["stdout"] == "aaaaaaaaaa"
    whole = executors._shell_call(_shell_item([cmd]), settings)
    assert whole["output"][0]["stdout"] == "aaaaaaaaaaaaaaaaaaaa\nbbbb\n"


def _recording_popen(monkeypatch):
    """Records every process _run_live starts, so a test can check its group is gone and kill what a failure left."""
    started = []
    real = executors.subprocess.Popen

    def popen(*args, **kwargs):
        proc = real(*args, **kwargs)
        started.append(proc)
        return proc

    monkeypatch.setattr(executors.subprocess, "Popen", popen)
    return started


def _kill_all(started):
    for proc in started:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def test_ctrl_c_kills_the_running_command_and_reports_it(monkeypatch):
    # the command runs in its own session, outside the terminal's SIGINT, so the kill is the only thing that ends it
    class _Interrupted(executors.selectors.DefaultSelector):
        def select(self, timeout=None):
            raise KeyboardInterrupt

    monkeypatch.setattr(executors.selectors, "DefaultSelector", _Interrupted)
    started = _recording_popen(monkeypatch)
    try:
        result = executors._run_live("exec sleep 30", None)
        assert result == ("", "[interrupted by user]\n", {"type": "exit", "exit_code": executors.SIGINT_EXIT}, True)
        with pytest.raises(ProcessLookupError):
            os.killpg(started[0].pid, 0)
    finally:
        _kill_all(started)


def test_a_watch_that_breaks_still_kills_its_command(monkeypatch):
    started = _recording_popen(monkeypatch)

    def broken(proc, timeout_s, capture_limit):
        raise RuntimeError("watch bug")

    monkeypatch.setattr(executors, "_watch", broken)
    try:
        with pytest.raises(RuntimeError, match="watch bug"):
            executors._run_live("exec sleep 30", None)
        with pytest.raises(ProcessLookupError):
            os.killpg(started[0].pid, 0)
        assert started[0].stdout.closed and started[0].stderr.closed
    finally:
        _kill_all(started)


def test_a_command_that_cannot_start_leaves_the_others_their_output(monkeypatch, tmp_path):
    # one answer for the whole call would hide that the first command ran, and the model would run it again
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(_shell_item(["echo ran", "bad\0command", "echo third"]), _settings(tmp_path))
    first, second, third = result["output"]
    assert first["stdout"] == "ran\n" and third["stdout"] == "third\n"
    assert second == {"stdout": "", "stderr": "error: the command could not be run: ValueError: embedded null byte",
                      "outcome": {"type": "exit", "exit_code": 1}}


def test_interrupted_command_skips_followers(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    monkeypatch.setattr(
        executors, "_run_live",
        lambda cmd, t, cap=None, cwd=None: ("partial", "", {"type": "exit", "exit_code": 130}, True),
    )
    result = executors._shell_call(_shell_item(["one", "two"]), _settings(tmp_path))
    first, second = result["output"]
    assert first["outcome"]["exit_code"] == 130
    assert second["stderr"].startswith("skipped:")


# -- apply_patch ------------------------------------------------------------


def test_patch_create_writes_file(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    target = tmp_path / "sub" / "new.txt"
    result = executors._apply_patch_call(_patch_item("create_file", target, "+hello\n+"), Settings())
    assert result["status"] == "completed"
    assert target.read_text() == "hello\n"  # the trailing "+" is the final newline


def test_patch_update_applies_and_keeps_permissions(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    target = tmp_path / "f.txt"
    target.write_text("a\nb\n")
    os.chmod(target, 0o640)
    result = executors._apply_patch_call(_patch_item("update_file", target, "-a\n+A\n"), Settings())
    assert result["status"] == "completed"
    assert target.read_text() == "A\nb\n"
    assert (target.stat().st_mode & 0o777) == 0o640  # atomic replace kept the mode


def test_patch_relative_path_lands_in_the_output_folder(monkeypatch, tmp_path):
    # a rootless path is relative to the output folder, where the shell runs, not to minx's launch directory
    from minx.tools import builtin_tools

    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    settings = _settings(tmp_path)
    monkeypatch.setattr(builtin_tools, "_workdir", settings.out_dir)  # what startup configures from the same folder
    result = executors._apply_patch_call(
        _patch_item("create_file", "notes/todo.txt", "+hello\n+"), settings
    )
    assert result["status"] == "completed"
    assert (settings.out_dir / "notes" / "todo.txt").read_text() == "hello\n"


def test_patch_delete_removes_file(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    target = tmp_path / "gone.txt"
    target.write_text("x")
    result = executors._apply_patch_call(_patch_item("delete_file", target), Settings())
    assert result["status"] == "completed"
    assert not target.exists()


def test_patch_decline_touches_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)
    target = tmp_path / "f.txt"
    target.write_text("keep")
    result = executors._apply_patch_call(_patch_item("update_file", target, "-keep\n+lose\n"), Settings())
    assert result["status"] == "failed" and "declined" in result["output"]
    assert target.read_text() == "keep"


def test_patch_unknown_operation_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    result = executors._apply_patch_call(_patch_item("rename_file", tmp_path / "f"), Settings())
    assert result["status"] == "failed" and "unknown operation" in result["output"]


def test_patch_error_reported_as_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    target = tmp_path / "f.txt"
    target.write_text("actual\n")
    result = executors._apply_patch_call(
        _patch_item("update_file", target, "-not there\n+x\n"), Settings()
    )
    assert result["status"] == "failed" and "PatchError" in result["output"]
    assert target.read_text() == "actual\n"


def test_patch_failed_replace_leaves_original_and_no_temp(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(executors.os, "replace", boom)
    target = tmp_path / "f.txt"
    target.write_text("original\n")
    result = executors._apply_patch_call(
        _patch_item("update_file", target, "-original\n+changed\n"), Settings()
    )
    assert result["status"] == "failed"
    assert target.read_text() == "original\n"  # untouched by the failed write
    assert list(tmp_path.iterdir()) == [target]  # temp file cleaned up


def test_patch_on_a_non_utf8_file_fails_it_does_not_raise(monkeypatch, tmp_path):
    # UnicodeDecodeError is a ValueError, not an OSError; uncaught, the model would read its patch as interrupted
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    target = tmp_path / "bin.dat"
    target.write_bytes(b"\xff\xfe\x00\x01binary\x80")
    result = executors._apply_patch_call(_patch_item("update_file", target, "-x\n+y\n"), Settings())
    assert result["status"] == "failed" and "UnicodeDecodeError" in result["output"]
    assert target.read_bytes() == b"\xff\xfe\x00\x01binary\x80"


def test_write_atomic_drops_setuid_bits(tmp_path):
    # a patch rewrites contents with model-authored text; the bits that made the old contents privileged must not carry over
    target = tmp_path / "helper.sh"
    target.write_text("original\n")
    os.chmod(target, 0o4755)  # noqa: S103  the setuid bit is what this test is about
    executors._write_atomic(target, "replaced\n")
    assert target.read_text() == "replaced\n"
    assert (target.stat().st_mode & 0o7777) == 0o755  # setuid gone, permissions kept


def test_interrupted_outputs_skips_a_call_with_no_id():
    # a call item missing its id is skipped, never answered with a KeyError
    items = [
        {"type": "function_call", "name": "x", "arguments": "{}"},
        {"type": "mcp_approval_request", "server_label": "lab", "name": "t"},
        {"type": "shell_call", "call_id": "s1", "action": {"commands": ["ls"]}},
    ]
    stubs = executors.interrupted_outputs(items)
    assert [s["type"] for s in stubs] == ["shell_call_output"]


def test_write_atomic_new_file_gets_open_default_mode(tmp_path):
    target = tmp_path / "fresh.txt"
    executors._write_atomic(target, "body")
    umask = os.umask(0)
    os.umask(umask)
    assert target.read_text() == "body"
    assert (target.stat().st_mode & 0o777) == (0o666 & ~umask)


# -- MCP approval -----------------------------------------------------------


def _mcp_item(arguments='{"a": 1}'):
    return SimpleNamespace(
        type="mcp_approval_request", id="req1", server_label="lab",
        name="tool_x", arguments=arguments,
    )


def test_mcp_approval_approve(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    response = executors._mcp_approval(_mcp_item(), Settings())
    assert response == {
        "type": "mcp_approval_response", "approval_request_id": "req1", "approve": True,
    }


def test_mcp_approval_decline_carries_reason(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)
    response = executors._mcp_approval(_mcp_item(), Settings())
    assert response["approve"] is False
    assert response["reason"] == "declined by user"


def test_mcp_approval_tolerates_non_json_arguments(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    response = executors._mcp_approval(_mcp_item(arguments="not json"), Settings())
    assert response["approve"] is True


# -- custom tool (run_python) ------------------------------------------------


def test_run_python_decline(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)
    item = SimpleNamespace(type="custom_tool_call", call_id="k1",
                           name="run_python", input="print(1)")
    result = executors._custom_tool_call(item, Settings())
    assert result["type"] == "custom_tool_call_output"
    assert "declined" in result["output"]


def test_unknown_custom_tool_reports_error():
    item = SimpleNamespace(type="custom_tool_call", call_id="k2",
                           name="mystery", input="")
    result = executors._custom_tool_call(item, Settings())
    assert result["output"].startswith("error: unknown custom tool")


# -- programmatic tool calling: the caller round-trip -------------------------


_PROGRAM = SimpleNamespace(type="program", caller_id="prog_1")


def test_caller_is_echoed_verbatim_on_every_output_that_carries_one(monkeypatch, tmp_path):
    # A program-produced call only resumes when its caller comes back unchanged.
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)

    call = _shell_item(["echo hi"])
    call.caller = _PROGRAM
    assert executors._execute(call, _settings(tmp_path))["caller"] == _PROGRAM

    fn = SimpleNamespace(type="function_call", call_id="c1", name="get_local_time",
                         arguments='{"timezone": null}', caller=_PROGRAM)
    assert executors._execute(fn, Settings())["caller"] == _PROGRAM

    target = tmp_path / "f.txt"
    target.write_text("a\n")
    patch = _patch_item("update_file", target, "-a\n+A\n")
    patch.caller = _PROGRAM
    assert executors._execute(patch, Settings())["caller"] == _PROGRAM

    # run_python is emitted program-callable, so its output carries one too, live and in the stub alike
    custom = SimpleNamespace(type="custom_tool_call", call_id="k9",
                             name="run_python", input="print(1)", caller=_PROGRAM)
    assert executors._execute(custom, Settings())["caller"] == _PROGRAM


def test_a_direct_call_carries_no_caller(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)
    result = executors._execute(_shell_item(["echo hi"]), _settings(tmp_path))
    assert "caller" not in result
    fn = SimpleNamespace(type="function_call", call_id="c1", name="get_local_time",
                         arguments='{"timezone": null}')
    assert "caller" not in executors._execute(fn, Settings())
    custom = SimpleNamespace(type="custom_tool_call", call_id="k8",
                             name="run_python", input="print(1)")
    assert "caller" not in executors._execute(custom, Settings())


def test_caller_dumps_a_pydantic_model_to_json():
    class _Caller:
        def model_dump(self, **kwargs):
            return {"type": "program", "caller_id": "prog_9"}

    fn = SimpleNamespace(type="function_call", call_id="c2", name="get_local_time",
                         arguments='{"timezone": null}', caller=_Caller())
    assert executors._execute(fn, Settings())["caller"] == {
        "type": "program", "caller_id": "prog_9"
    }


def test_interrupt_stubs_keep_the_caller():
    caller = {"type": "program", "caller_id": "prog_2"}
    items = [
        {"type": "function_call", "call_id": "f1", "name": "x", "arguments": "{}",
         "caller": caller},
        {"type": "custom_tool_call", "call_id": "k1", "name": "run_python", "input": "", "caller": caller},
        {"type": "shell_call", "call_id": "s1", "action": {"commands": ["ls"]},
         "caller": caller},
        {"type": "apply_patch_call", "call_id": "a1", "operation": {}, "caller": caller},
        {"type": "function_call", "call_id": "f2", "name": "y", "arguments": "{}"},
    ]
    by = {s["call_id"]: s for s in executors.interrupted_outputs(items)}
    for call_id in ("f1", "k1", "s1", "a1"):
        assert by[call_id]["caller"] == caller, call_id
    assert "caller" not in by["f2"]  # a direct call gains nothing


def test_a_crashed_program_call_still_answers_with_its_caller(monkeypatch):
    def crash(item, settings):
        raise RuntimeError("bug")

    monkeypatch.setattr(executors, "_execute", crash)
    done: list[dict] = []
    executors.execute_all([SimpleNamespace(type="function_call", call_id="f1", caller=_PROGRAM)], Settings(), done)
    assert done == [{"type": "function_call_output", "call_id": "f1", "output": "error: RuntimeError: bug", "caller": _PROGRAM}]


def test_program_items_are_not_local_work():
    # the hosted runtime owns program items; the client answers only its own calls
    items = [
        SimpleNamespace(type="program"),
        SimpleNamespace(type="program_output"),
        SimpleNamespace(type="function_call"),
    ]
    work = executors.collect_work(SimpleNamespace(output=items))
    assert [w.type for w in work] == ["function_call"]
    assert executors.interrupted_outputs(
        [{"type": "program", "call_id": "p1", "code": "", "fingerprint": "f"}]
    ) == []


# -- --auto across every gate ------------------------------------------------


def test_auto_answers_the_patch_mcp_and_python_gates(monkeypatch, tmp_path):
    # auto alone, without yes, is how /auto on arrives; no gate in this module may reach a prompt
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    settings = Settings()
    settings.auto = True

    target = tmp_path / "f.txt"
    target.write_text("a\n")
    patched = executors._apply_patch_call(_patch_item("update_file", target, "-a\n+A\n"), settings)
    assert patched["status"] == "completed" and target.read_text() == "A\n"

    assert executors._mcp_approval(_mcp_item(), settings)["approve"] is True

    item = SimpleNamespace(type="custom_tool_call", call_id="k3",
                           name="run_python", input="print('ran')")
    assert "ran" in executors._custom_tool_call(item, settings)["output"]

    settings.out_dir = tmp_path / "out"
    monkeypatch.setattr(jobs, "start", lambda commands, out_dir: SimpleNamespace(id=3, log_path=out_dir / "j.log"))
    assert "job 3" in executors._shell_call(_shell_item(["echo hi"]), settings)["output"][0]["stdout"]


# -- the read gate -------------------------------------------------------------


def _read_call(path):
    return SimpleNamespace(type="function_call", call_id="r1", name="read_file",
                           arguments=f'{{"path": "{path}", "start_line": null, "end_line": null}}')


def test_reads_inside_the_output_folder_run_unasked(monkeypatch, tmp_path):
    from minx.tools import builtin_tools

    out = tmp_path / "out"
    out.mkdir()
    (out / "notes.txt").write_text("mine\n")
    monkeypatch.setattr(builtin_tools, "_workdir", out)
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("a read in the output folder must not ask"))
    assert executors._function_call(_read_call("notes.txt"), Settings())["output"] == "mine\n"


def test_reads_elsewhere_ask_and_a_no_reads_nothing(monkeypatch, tmp_path):
    from minx.tools import builtin_tools

    secret = tmp_path / "secret.txt"
    secret.write_text("private\n")
    monkeypatch.setattr(builtin_tools, "_workdir", tmp_path / "out")
    asked = []
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append((prompt, auto_yes)) or False)
    result = executors._function_call(_read_call(secret), Settings())
    assert asked == [(f"read {secret.resolve()}?", False)]
    assert "private" not in result["output"] and "declined" in result["output"]


def test_a_symlink_out_of_the_output_folder_is_gated_where_it_points(monkeypatch, tmp_path):
    from minx.tools import builtin_tools

    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "secret.txt").write_text("private\n")
    (out / "innocent.txt").symlink_to(tmp_path / "secret.txt")
    monkeypatch.setattr(builtin_tools, "_workdir", out)
    asked = []
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append(prompt) or False)
    executors._function_call(_read_call("innocent.txt"), Settings())
    assert asked == [f"read {(tmp_path / 'secret.txt').resolve()}?"]


def test_yes_and_auto_answer_the_read_gate(monkeypatch, tmp_path, capsys):
    from minx.tools import builtin_tools

    elsewhere = tmp_path / "e.txt"
    elsewhere.write_text("there\n")
    monkeypatch.setattr(builtin_tools, "_workdir", tmp_path / "out")
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    for flag in ("yes", "auto"):
        assert executors._function_call(_read_call(elsewhere), _settings(tmp_path, **{flag: True}))["output"] == "there\n"
    assert capsys.readouterr().out.count("[auto-approved]") == 2


# -- shell: the edges ----------------------------------------------------------


def test_an_empty_shell_call_is_answered_without_asking(monkeypatch):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: pytest.fail("nothing to run, nothing to ask"))
    result = executors._shell_call(_shell_item([], max_output_length=5), Settings())
    assert result == {"type": "shell_call_output", "call_id": "s1", "output": [], "max_output_length": 5}


def test_a_command_that_never_stops_printing_still_meets_its_deadline(monkeypatch, tmp_path):
    import time

    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    # a tee slower than yes writes keeps the pipe full, so no pass through the loop is ever a quiet one
    monkeypatch.setattr(ui, "write_dim", lambda text: time.sleep(0.001))
    result = executors._shell_call(_shell_item(["yes"], timeout_ms=300, max_output_length=10), _settings(tmp_path))
    assert result["output"][0]["outcome"] == {"type": "timeout"}


def test_a_command_that_closed_its_pipes_does_not_spin_the_loop(monkeypatch):
    # a pipe at its end reads ready forever, so a loop that keeps it registered spins a core until the command exits
    selects = []

    class _CountingSelector(executors.selectors.DefaultSelector):
        def select(self, timeout=None):
            selects.append(timeout)
            return super().select(timeout)

    monkeypatch.setattr(executors.selectors, "DefaultSelector", _CountingSelector)
    result = executors._run_live("exec sleep 0.2 >/dev/null 2>&1", None)
    wakers = ("stdout", "stderr", "exit")  # each descriptor the loop registers wakes it at most once
    assert result == ("", "", {"type": "exit", "exit_code": 0}, False)
    assert len(selects) <= len(wakers)


def test_a_cut_output_says_so_inside_the_budget(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(
        _shell_item(["printf '%0500d' 0"], max_output_length=200), _settings(tmp_path)
    )
    stdout = result["output"][0]["stdout"]
    assert len(stdout) == 200
    assert stdout.endswith("[max_output_length=200 reached; the terminal showed the rest]")


def test_a_cut_stderr_carries_the_note_when_stdout_fits():
    out, err = executors._truncate_pair("ok\n", "e" * 500, 120)
    assert out == "ok\n" and len(out) + len(err) == 120
    assert err.endswith("the terminal showed the rest]")


def test_commands_get_no_terminal_input(monkeypatch, tmp_path):
    # cat on an inherited stdin would read the user's keystrokes and never return; a pipe nobody closes stands in for the terminal
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        result = executors._shell_call(_shell_item(["cat; echo done"]), _settings(tmp_path))
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)
    assert result["output"][0]["stdout"] == "done\n"


def test_a_command_killed_by_a_signal_reports_as_the_shell_does(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(_shell_item(["kill -9 $$"]), _settings(tmp_path))
    assert result["output"][0]["outcome"] == {"type": "exit", "exit_code": 137}


def test_an_absurd_timeout_is_no_deadline_rather_than_a_crash(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    for timeout_ms in (2**31 - 1, 2**31, 10**15, 10**400):  # the longest wait Linux's epoll takes, and past it
        result = executors._shell_call(_shell_item(["echo ok"], timeout_ms=timeout_ms), _settings(tmp_path))
        assert result["output"][0] == {"stdout": "ok\n", "stderr": "", "outcome": {"type": "exit", "exit_code": 0}}


def test_the_background_note_names_the_job_without_claiming_who_chose_it(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "start", lambda commands, out_dir: SimpleNamespace(id=5, log_path=out_dir / "j.log"))
    result = executors._shell_call(_shell_item(["a"]), _settings(tmp_path, auto=True))
    note = result["output"][0]["stdout"]
    assert "job 5" in note and "check_job" in note and "each in its own shell" in note
    assert "user backgrounded" not in note  # --auto sent it there, not the user


# -- python and patches: the reviewed bytes are the bytes that act ------------


def test_run_python_shows_and_runs_the_same_normalized_source(monkeypatch, tmp_path):
    from minx.tools import builtin_tools

    shown = []
    monkeypatch.setattr(ui, "show_block", lambda body, title: shown.append(body))
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    monkeypatch.setattr(builtin_tools, "_workdir", tmp_path)
    item = SimpleNamespace(type="custom_tool_call", call_id="k4", name="run_python",
                           input="print('a')\rprint('b')\r\n")
    output = executors._custom_tool_call(item, Settings())["output"]
    assert shown == ["print('a')\nprint('b')\n"]
    assert "stdout:\na\nb\n" in output


def test_update_keeps_a_crlf_file_crlf(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    target = tmp_path / "win.txt"
    target.write_bytes(b"a\r\nb\r\nc\r\n")
    result = executors._apply_patch_call(_patch_item("update_file", target, "-b\n+B\n"), Settings())
    assert result["status"] == "completed"
    assert target.read_bytes() == b"a\r\nB\r\nc\r\n"


def test_a_patch_through_a_symlink_writes_its_target(monkeypatch, tmp_path):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    real = tmp_path / "real.txt"
    real.write_text("a\n")
    link = tmp_path / "link.txt"
    link.symlink_to(real)
    result = executors._apply_patch_call(_patch_item("update_file", link, "-a\n+A\n"), Settings())
    assert result["status"] == "completed"
    assert link.is_symlink()  # the link survives
    assert real.read_text() == "A\n"


def test_an_unknown_home_in_a_patch_path_fails_the_patch(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    result = executors._apply_patch_call(
        _patch_item("create_file", "~nosuchuser123456xyz/x.txt", "+x"), Settings()
    )
    assert result["status"] == "failed" and "RuntimeError" in result["output"]


def test_a_patch_path_that_cannot_resolve_fails_before_any_question(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: pytest.fail("a path that cannot resolve must not ask"))
    for op_type in ("create_file", "update_file", "delete_file"):
        result = executors._apply_patch_call(_patch_item(op_type, "~nosuchuser123456xyz/x.txt", "+x"), Settings())
        assert result["status"] == "failed" and "RuntimeError" in result["output"], op_type


def test_a_patch_through_a_symlink_asks_about_the_real_target(monkeypatch, tmp_path):
    from minx.tools import builtin_tools

    out = tmp_path / "out"
    out.mkdir()
    real = tmp_path / "elsewhere.txt"
    real.write_text("a\n")
    (out / "innocent.txt").symlink_to(real)
    monkeypatch.setattr(builtin_tools, "_workdir", out)
    asked, shown = [], []
    monkeypatch.setattr(ui, "show_block", lambda body, title: shown.append(title))
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append(prompt) or False)
    result = executors._apply_patch_call(_patch_item("update_file", "innocent.txt", "-a\n+A\n"), Settings())
    assert asked == [f"update_file {real.resolve()}?"]
    assert shown == ["apply_patch update_file innocent.txt"]  # the review block keeps the name the model wrote
    assert result["status"] == "failed" and real.read_text() == "a\n"


def test_a_relative_patch_path_is_asked_about_under_the_output_folder(monkeypatch, tmp_path):
    from minx.tools import builtin_tools

    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(builtin_tools, "_workdir", out)
    asked = []
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append(prompt) or True)
    result = executors._apply_patch_call(_patch_item("create_file", "notes/todo.txt", "+hi"), Settings())
    assert asked == [f"create_file {(out / 'notes' / 'todo.txt').resolve()}?"]
    assert result["output"] == "create_file applied to notes/todo.txt"  # no file exists there to replace
    assert (out / "notes" / "todo.txt").read_text() == "hi"


def test_create_file_over_an_existing_file_says_it_replaces_it(monkeypatch, tmp_path, capsys):
    target = tmp_path / "old.txt"
    target.write_text("old\n")
    asked = []
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append(prompt) or False)
    declined = executors._apply_patch_call(_patch_item("create_file", target, "+new\n+"), Settings())
    assert asked == [f"create_file {target.resolve()}, replacing the file there?"]
    assert declined["status"] == "failed" and target.read_text() == "old\n"
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: True)
    approved = executors._apply_patch_call(_patch_item("create_file", target, "+new\n+"), Settings())
    note = f"create_file applied to {target}, replacing the file that was there"
    assert approved == {"type": "apply_patch_call_output", "call_id": "p1", "status": "completed", "output": note}
    assert target.read_text() == "new\n"
    assert note in capsys.readouterr().out


def test_an_empty_diff_is_reviewed_as_one_and_only_a_delete_says_delete(monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr(ui, "show_block", lambda body, title: shown.append(body))
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)
    for op_type in ("create_file", "update_file", "delete_file"):
        executors._apply_patch_call(_patch_item(op_type, tmp_path / "f.txt"), Settings())
    assert shown == ["(empty diff)", "(empty diff)", "(no diff: delete)"]


def test_a_delete_through_a_symlink_is_asked_about_the_link_not_its_target(monkeypatch, tmp_path):
    from minx.tools import builtin_tools

    out = tmp_path / "out"
    out.mkdir()
    real = tmp_path / "keep.txt"
    real.write_text("keep\n")
    link = out / "link.txt"
    link.symlink_to(real)
    monkeypatch.setattr(builtin_tools, "_workdir", out)
    asked = []
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append(prompt) or True)
    result = executors._apply_patch_call(_patch_item("delete_file", "link.txt"), Settings())
    assert asked == [f"delete_file {out.resolve() / 'link.txt'}?"]
    assert result["status"] == "completed"
    assert not link.is_symlink() and real.read_text() == "keep\n"  # the link goes, its target stays


def test_labels_and_mcp_args_of_any_shape_never_raise(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)
    for arguments in ("[1, 2]", "[" * 100_000, '{"categories": 5}', "null"):
        fn = SimpleNamespace(type="function_call", call_id="c", name="fetch_news", arguments=arguments)
        assert executors._call_label(fn)
        assert executors._mcp_approval(_mcp_item(arguments), Settings())["approve"] is False


def test_a_function_call_with_non_object_arguments_is_answered(monkeypatch):
    fn = SimpleNamespace(type="function_call", call_id="c", name="create_tool", arguments="[1]")
    assert executors._function_call(fn, Settings())["output"].startswith("error:")
