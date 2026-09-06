"""Local-work dispatch: approval gates, live shell execution, truncation
budget math, atomic patch writes, and MCP approval shapes. This module is the
security boundary, so decline paths matter as much as success paths."""

import os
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
    assert executors.ephemeral_call_ids(work) == {"c1"}


def test_execute_unknown_type_raises():
    with pytest.raises(ValueError):
        executors._execute(SimpleNamespace(type="alien_call"), Settings())


def test_function_call_output_shape():
    item = SimpleNamespace(
        type="function_call", call_id="c9", name="get_local_time",
        arguments='{"timezone": null}',
    )
    result = executors._function_call(item)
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
    executors._function_call(_memory_call("search_memory", '{"query": "x", "max_results": null}'))
    out = capsys.readouterr().out
    assert "memory search failed" in out
    assert "0 hit(s)" not in out  # a failure must never masquerade as empty


def test_search_memory_hit_count_and_empty_states(monkeypatch, capsys):
    from minx.tools import builtin_tools
    outputs = iter(["[a] one\n[b] two", "no matching memories", "no memories stored yet"])
    monkeypatch.setitem(
        builtin_tools._HANDLERS, "search_memory", lambda args: next(outputs)
    )
    for _ in range(3):
        executors._function_call(_memory_call("search_memory", '{"query": "x", "max_results": null}'))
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
    executors._function_call(_memory_call("save_memory", args))
    executors._function_call(_memory_call("save_memory", args))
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
    # An output answers only a call of its own type; a shared call_id across two
    # call kinds must not let one output silently answer the other.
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
    # Whatever a command writes or downloads by a relative path lands in the
    # day's output folder, which is created for it when it does not exist yet.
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
    # The API defines max_output_length per command, not as one pool shared
    # across the batch: a later command must not be starved by an earlier one.
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    result = executors._shell_call(
        _shell_item(["printf abcdefgh", "printf xyz"], max_output_length=5), _settings(tmp_path)
    )
    first, second = result["output"]
    assert first["stdout"] == "abcde"
    assert second["stdout"] == "xyz"  # its own budget, untouched by the first
    assert result["max_output_length"] == 5  # echoed back per the API contract


def test_shell_zero_timeout_is_a_bound_not_an_absence(monkeypatch, tmp_path):
    # 0 means "no time", the way max_output_length=0 means "no output"; a falsy
    # check would read it as "unset" and run the command unbounded.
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
    settings.yes = True  # --auto carries both; the narrower answer wins at this gate
    result = executors._shell_call(_shell_item(["echo hi"]), settings)
    assert started["args"] == (["echo hi"], tmp_path)
    assert "job 7" in result["output"][0]["stdout"]
    assert "[auto-backgrounded]" in capsys.readouterr().out


def test_capture_is_bounded_by_the_models_own_limit_not_the_tee(monkeypatch, tmp_path):
    # The only ceiling is max_output_length. With none set the model asked for
    # everything, so nothing is withheld.
    monkeypatch.setattr(ui, "confirm_shell", lambda *a, **k: "yes")
    cmd = "printf 'aaaaaaaaaaaaaaaaaaaa\\nbbbb\\n'"
    settings = _settings(tmp_path)
    capped = executors._shell_call(_shell_item([cmd], max_output_length=10), settings)
    assert capped["output"][0]["stdout"] == "aaaaaaaaaa"
    whole = executors._shell_call(_shell_item([cmd]), settings)
    assert whole["output"][0]["stdout"] == "aaaaaaaaaaaaaaaaaaaa\nbbbb\n"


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
    # A path the model gives without a root is relative to the output folder,
    # the same place its shell commands run, not to wherever minx was launched.
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    settings = _settings(tmp_path)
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
    # UnicodeDecodeError is a ValueError, not an OSError: uncaught it escapes as
    # an "unexpected error" and the model is told its patch was interrupted.
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: True)
    target = tmp_path / "bin.dat"
    target.write_bytes(b"\xff\xfe\x00\x01binary\x80")
    result = executors._apply_patch_call(_patch_item("update_file", target, "-x\n+y\n"), Settings())
    assert result["status"] == "failed" and "UnicodeDecodeError" in result["output"]
    assert target.read_bytes() == b"\xff\xfe\x00\x01binary\x80"


def test_write_atomic_drops_setuid_bits(tmp_path):
    # A patch rewrites contents with model-authored text; the elevated bits that
    # made the old contents privileged must not carry over to the new ones.
    target = tmp_path / "helper.sh"
    target.write_text("original\n")
    os.chmod(target, 0o4755)  # noqa: S103  the setuid bit is what this test is about
    executors._write_atomic(target, "replaced\n")
    assert target.read_text() == "replaced\n"
    assert (target.stat().st_mode & 0o7777) == 0o755  # setuid gone, permissions kept


def test_interrupted_outputs_skips_a_call_with_no_id():
    # The membership test used .get but the stub built with [], so a call item
    # missing its id raised KeyError instead of being skipped.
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

    # run_python is emitted program-callable, so its output carries one too,
    # on the live path and in the interrupt stub alike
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
        {"type": "shell_call", "call_id": "s1", "action": {"commands": ["ls"]},
         "caller": caller},
        {"type": "apply_patch_call", "call_id": "a1", "operation": {}, "caller": caller},
        {"type": "function_call", "call_id": "f2", "name": "y", "arguments": "{}"},
    ]
    by = {s["call_id"]: s for s in executors.interrupted_outputs(items)}
    assert by["f1"]["caller"] == caller
    assert by["s1"]["caller"] == caller
    assert by["a1"]["caller"] == caller
    assert "caller" not in by["f2"]  # a direct call gains nothing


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
    # --auto carries yes with it, so no gate in this module reaches a prompt
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    settings = Settings()
    settings.auto, settings.yes = True, True

    target = tmp_path / "f.txt"
    target.write_text("a\n")
    patched = executors._apply_patch_call(_patch_item("update_file", target, "-a\n+A\n"), settings)
    assert patched["status"] == "completed" and target.read_text() == "A\n"

    assert executors._mcp_approval(_mcp_item(), settings)["approve"] is True

    item = SimpleNamespace(type="custom_tool_call", call_id="k3",
                           name="run_python", input="print('ran')")
    assert "ran" in executors._custom_tool_call(item, settings)["output"]
