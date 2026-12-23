"""cli.main: the eager failures, their exit codes and order, saved settings under the switches, the REPL loop that nothing typed may end, and memory flushed and jobs reported however the session ends."""

import io
import json
import sys
from types import SimpleNamespace

import httpx2
import pytest
from openai import APIConnectionError, APIStatusError, OpenAIError

from minx import cli, commands, memory
from minx.core.conversation import SessionUsage, StatelessState
from minx.memory.backends import MemoryBackendError
from minx.settings import Settings
from minx.tools import executors


@pytest.fixture
def harness(tmp_path, monkeypatch):
    """Neutralises everything main() reaches outside the process."""
    monkeypatch.setenv("HOME", str(tmp_path))
    seen = SimpleNamespace(
        turns=[], flushes=0, listeners=[], loops=0, tools_dir=None, held=None, workdir=None, configured=[],
        real_loop=cli._repl_loop,
    )

    client = SimpleNamespace(models=SimpleNamespace(retrieve=lambda model: None))
    monkeypatch.setattr(cli, "OpenAI", lambda: client)
    monkeypatch.setattr(cli.connection, "Connection", lambda client: ("open to", client))
    monkeypatch.setattr(memory, "configure", seen.configured.append)
    monkeypatch.setattr(memory, "digest", lambda: "- a durable fact")
    monkeypatch.setattr(memory, "set_digest_listener", seen.listeners.append)
    monkeypatch.setattr(
        memory, "flush", lambda: setattr(seen, "flushes", seen.flushes + 1)
    )
    monkeypatch.setattr(
        cli.engine, "run_turn", lambda repl, items: seen.turns.append((repl, items)) or True
    )

    def configure_usertools(directory, held):
        seen.tools_dir, seen.held = directory, held

    monkeypatch.setattr(cli.usertools, "configure", configure_usertools)
    monkeypatch.setattr(
        cli.builtin_tools, "configure", lambda workdir: setattr(seen, "workdir", workdir)
    )
    monkeypatch.setattr(cli, "_init_readline", lambda settings: None)
    monkeypatch.setattr(cli, "_save_history", lambda path: None)

    def loop(repl):
        seen.loops += 1
        seen.connection = repl.connection
        repl.usage.add(None, repl.settings.model, 0, 0)

    monkeypatch.setattr(cli, "_repl_loop", loop)
    seen.client = client
    return seen


def _exit_code(argv):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    return exc.value.code


def _api_status_error(message="nope", status=404):
    request = httpx2.Request("GET", "https://api.openai.com/v1/models/x")
    return APIStatusError(message, response=httpx2.Response(status, request=request), body=None)


# -- the one-shot path --------------------------------------------------------


def test_prompt_runs_one_turn_and_never_enters_the_repl(harness, capsys):
    cli.main(["--prompt", "how many moons"])
    assert harness.loops == 0
    assert len(harness.turns) == 1
    repl, items = harness.turns[0]
    assert items == [{"role": "user", "content": "how many moons"}]
    assert repl.transcript == [("you", "how many moons")]
    assert repl.connection is None  # one request gains nothing by a connection held open
    assert harness.flushes == 1  # retention drained before exit
    assert "/help" not in capsys.readouterr().out  # no banner on a one-shot


def test_a_prompt_that_is_not_utf8_is_sent_and_kept_with_the_byte_marked(harness):
    # argv hands the byte over as a lone surrogate, which encodes nowhere
    cli.main(["--prompt", "caf\udce9"])
    repl, items = harness.turns[0]
    assert (items[0]["content"], repl.transcript) == ("caf?", [("you", "caf?")])


def test_startup_loads_the_digest_and_registers_the_listener(harness):
    cli.main(["--prompt", "hi"])
    repl, _ = harness.turns[0]
    assert repl.settings.memory_digest == "- a durable fact"
    assert len(harness.listeners) == 1
    # the listener is what pushes a fresh digest into the very next request
    harness.listeners[0]("- a newer fact")
    assert repl.settings.memory_digest == "- a newer fact"


def test_a_dying_one_shot_turn_still_flushes_memory_and_exits_1(harness, monkeypatch, capsys):
    def boom(repl, items):
        raise RuntimeError("model exploded")

    monkeypatch.setattr(cli.engine, "run_turn", boom)
    assert _exit_code(["--prompt", "hi"]) == 1  # the crash stays inside; the exit code tells a script
    assert harness.flushes == 1
    assert "unexpected error: RuntimeError: model exploded" in capsys.readouterr().out


def test_an_interrupted_one_shot_turn_still_flushes_memory_and_exits_1(harness, monkeypatch, capsys):
    def stop(repl, items):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.engine, "run_turn", stop)
    assert _exit_code(["--prompt", "hi"]) == 1
    assert harness.flushes == 1
    assert "turn interrupted" in capsys.readouterr().out


def test_a_one_shot_turn_that_did_not_finish_exits_1(harness, monkeypatch):
    # an API error or a failed response ends the turn early without raising; a script must still learn of it
    monkeypatch.setattr(cli.engine, "run_turn", lambda repl, items: False)
    assert _exit_code(["--prompt", "hi"]) == 1
    assert harness.flushes == 1


def test_an_empty_prompt_is_a_usage_error(harness):
    assert _exit_code(["--prompt", ""]) == 2
    assert harness.turns == []


def test_startup_crashing_after_memory_still_flushes_it(harness, monkeypatch):
    def boom(directory, held):
        raise OSError("tools dir unreadable")

    monkeypatch.setattr(cli.usertools, "configure", boom)
    with pytest.raises(OSError):
        cli.main([])
    assert harness.flushes == 1


def test_jobs_are_reported_before_the_flush(harness, monkeypatch):
    order = []
    monkeypatch.setattr(cli, "_report_jobs", lambda settings: order.append("jobs"))
    monkeypatch.setattr(memory, "flush", lambda: order.append("flush"))
    cli.main(["--prompt", "hi"])
    assert order == ["jobs", "flush"]  # a second Ctrl+C in the flush must not cost the report


def test_a_second_minx_on_the_same_memory_exits_2_before_reading_it(harness, tmp_path, capsys):
    import os

    held = cli._claim(tmp_path / ".minx")
    _saved(tmp_path / ".minx", {"effort": "extreme"})  # read, it would warn that the entry was skipped
    try:
        assert _exit_code(["--prompt", "hi"]) == 2
    finally:
        os.close(held)
    out = capsys.readouterr().out
    assert "in use by another minx" in out
    assert "effort skipped" not in out  # the file another minx may be rewriting is never read
    assert harness.configured == []  # nor is the single-writer store opened
    assert harness.turns == []


def test_ctrl_c_during_startup_exits_130_without_a_traceback(harness, monkeypatch, capsys):
    def interrupt(*_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(memory, "configure", interrupt)  # memory's warmup takes seconds
    assert _exit_code([]) == executors.SIGINT_EXIT
    monkeypatch.setattr(cli, "OpenAI", interrupt)
    assert _exit_code([]) == executors.SIGINT_EXIT
    assert capsys.readouterr().out.count("! interrupted") == 2
    assert harness.turns == []


def test_saved_auto_is_said_at_startup(harness, tmp_path, capsys):
    _saved(tmp_path / ".minx", {"auto": True})
    cli.main(["--prompt", "hi"])
    assert "auto is on from" in capsys.readouterr().out
    cli.main(["--auto", "--prompt", "hi"])
    assert "auto is on from" not in capsys.readouterr().out  # asked for on the command line, so no surprise


# -- the REPL path ------------------------------------------------------------


def test_repl_path_banners_loops_and_reports_the_session(harness, capsys):
    cli.main([])
    assert harness.loops == 1
    assert harness.connection == ("open to", harness.client)
    assert harness.flushes == 1
    out = capsys.readouterr().out
    assert "minx" in out and "stateless" in out and "/help" in out
    assert "digest loaded" in out
    assert "session: 1 API calls" in out


def test_usertools_directory_lives_under_the_memory_dir(harness, tmp_path):
    cli.main(["--memory-dir", str(tmp_path / "store"), "--prompt", "hi"])
    assert harness.tools_dir == tmp_path / "store" / "tools"


def test_tools_run_in_the_sessions_output_folder(harness, tmp_path):
    cli.main(["--out-dir", str(tmp_path / "day"), "--prompt", "hi"])
    repl, _ = harness.turns[0]
    assert harness.workdir == repl.settings.out_dir == tmp_path / "day"


def test_no_usertools_skips_the_registry_entirely(harness):
    cli.main(["--no-usertools", "--prompt", "hi"])
    assert harness.tools_dir is None


def test_the_client_tools_names_are_held_from_user_tools(harness):
    # a user tool by a client tool's name would ride tools[] beside it, and its calls could reach only one of the two
    perform = {
        "type": "function", "name": "perform", "description": "Act.", "strict": True,
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    }
    cli.main(["--bridge", "--client-tools", json.dumps([perform]), "--prompt", "hi"])
    assert harness.held == frozenset({"perform"})
    cli.main(["--prompt", "hi"])
    assert harness.held == frozenset()


def test_yes_alone_leaves_tool_creation_gated_and_auto_opens_it(harness, monkeypatch):
    # create_tool's gate yields to --auto only: reviewing model-authored code is the boundary --yes does not answer
    answered: list[bool] = []
    monkeypatch.setattr(executors.usertools, "dispatch", lambda name, arguments, auto: answered.append(auto) or "ok")
    call = SimpleNamespace(type="function_call", call_id="c", name="create_tool", arguments="{}")
    for argv in (["--yes", "--prompt", "hi"], ["--auto", "--prompt", "hi"]):
        cli.main(argv)
        executors._execute(call, harness.turns[-1][0].settings)
    assert answered == [False, True]


# -- saved settings -------------------------------------------------------------


def _saved(directory, entries):
    path = directory / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries))
    return path


def test_saved_settings_apply_and_switches_outrank_them(harness, tmp_path):
    path = _saved(tmp_path / ".minx", {"effort": "low", "model": "gpt-5.4"})
    cli.main(["--model", "gpt-5.5", "--prompt", "hi"])
    repl, _ = harness.turns[0]
    assert repl.settings.effort == "low" and repl.settings.model == "gpt-5.5"
    assert repl.saved.path == path
    commands.handle(repl, "/verbosity high")
    # the saved model stays, since --model held only for that launch
    assert json.loads(path.read_text()) == {"effort": "low", "model": "gpt-5.4", "verbosity": "high"}


def test_the_settings_file_moves_with_the_memory_dir(harness, tmp_path):
    _saved(tmp_path / ".minx", {"effort": "low"})
    _saved(tmp_path / "store", {"effort": "high"})
    cli.main(["--memory-dir", str(tmp_path / "store"), "--prompt", "hi"])
    repl, _ = harness.turns[0]
    assert repl.settings.effort == "high"


def test_a_bad_saved_entry_warns_and_startup_goes_on(harness, tmp_path, capsys):
    _saved(tmp_path / ".minx", {"effort": "extreme", "stats": True})
    cli.main(["--prompt", "hi"])
    repl, _ = harness.turns[0]
    assert repl.settings.stats is True and repl.settings.effort == Settings().effort
    assert "effort skipped" in capsys.readouterr().out


def test_a_rejected_saved_model_says_where_it_is_saved(harness, monkeypatch, tmp_path, capsys):
    path = _saved(tmp_path / ".minx", {"model": "retired-model"})

    def retrieve(model):
        raise _api_status_error("model not found")

    monkeypatch.setattr(harness.client.models, "retrieve", retrieve)
    assert _exit_code(["--prompt", "hi"]) == 1
    out = capsys.readouterr().out
    assert "cannot use model 'retired-model'" in out and str(path) in out
    assert "/model with a different model" in out  # the same model again would not change the file
    assert _exit_code(["--model", "other", "--prompt", "hi"]) == 1
    assert str(path) not in capsys.readouterr().out  # a switch named the model, so the file is not to blame


def test_the_model_check_names_what_failed(harness, monkeypatch, tmp_path, capsys):
    _saved(tmp_path / ".minx", {"model": "gpt-5.4"})
    for status, said in ((401, "refused the key"), (403, "refused the key"), (500, "API is unavailable"), (429, "API is unavailable")):
        def retrieve(model, status=status):
            raise _api_status_error("nope", status=status)

        monkeypatch.setattr(harness.client.models, "retrieve", retrieve)
        assert _exit_code(["--prompt", "hi"]) == 1
        out = capsys.readouterr().out
        assert said in out and "cannot use model" not in out, status
        assert "saved in" not in out  # the saved model is not the cause, so it is not blamed


# -- the eager failures, in the order main() makes them -----------------------


def test_bad_settings_exit_2_before_any_client(harness, monkeypatch, capsys):
    monkeypatch.setattr(cli, "OpenAI", lambda: pytest.fail("never reached"))
    assert _exit_code(["--auto-compact", "nan"]) == 2
    assert "must be a number" in capsys.readouterr().out


def test_a_missing_key_exits_1(harness, monkeypatch, capsys):
    def no_key():
        raise OpenAIError("api_key client option must be set")

    monkeypatch.setattr(cli, "OpenAI", no_key)
    assert _exit_code([]) == 1
    assert "OPENAI_API_KEY" in capsys.readouterr().out


def test_an_unusable_model_exits_1_before_the_first_turn(harness, monkeypatch, capsys):
    def retrieve(model):
        raise _api_status_error("model not found")

    monkeypatch.setattr(harness.client.models, "retrieve", retrieve)
    assert _exit_code(["--model", "ghost", "--prompt", "hi"]) == 1
    assert "cannot use model 'ghost'" in capsys.readouterr().out
    assert harness.turns == []


def test_an_unreachable_api_exits_1(harness, monkeypatch, capsys):
    def retrieve(model):
        raise APIConnectionError(
            request=httpx2.Request("GET", "https://api.openai.com/v1/models/x")
        )

    monkeypatch.setattr(harness.client.models, "retrieve", retrieve)
    assert _exit_code([]) == 1
    assert "cannot reach the API" in capsys.readouterr().out


def test_a_broken_memory_store_exits_2_without_guessing_why(harness, monkeypatch, capsys):
    def broken(settings):
        raise MemoryBackendError("memory backend failed to initialize: OSError: no key")

    monkeypatch.setattr(memory, "configure", broken)
    assert _exit_code([]) == 2
    out = capsys.readouterr().out
    assert "memory is required" in out and "no key" in out
    assert "another minx" not in out  # the lock is minx's own now, and it says so itself


def test_an_unknown_model_warns_but_still_starts(harness, capsys):
    cli.main(["--model", "mystery-9000", "--prompt", "hi"])
    out = capsys.readouterr().out
    assert "costs will not be estimated" in out
    assert "auto-compact is disarmed" in out
    assert len(harness.turns) == 1  # a warning, never a refusal


def test_a_programs_minx_leaves_the_output_link_alone(harness, tmp_path):
    cli.main(["--bridge", "--memory-dir", str(tmp_path / "program"), "--prompt", "hi"])
    assert not (tmp_path / "Offline").exists()
    cli.main(["--prompt", "hi"])
    assert (tmp_path / "Offline" / "MINX").is_symlink()


def test_the_output_link_waits_for_memory(harness, monkeypatch, tmp_path):
    # a start that fails at memory must leave nothing behind in the home
    def broken(settings):
        raise MemoryBackendError("down")

    monkeypatch.setattr(memory, "configure", broken)
    assert _exit_code(["--prompt", "hi"]) == 2
    assert not (tmp_path / "Offline").exists()


# -- the REPL loop itself: nothing typed at it may end the session ------------


def _loop(monkeypatch, script, run_turn=None, prepare=None):
    """Drives _repl_loop over scripted stdin, raising a scripted exception at the prompt; returns (repl, turns, compactions)."""
    remaining = list(script)

    def fake_input(prompt=""):
        if not remaining:
            raise EOFError
        item = remaining.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr("builtins.input", fake_input)
    turns: list = []
    compactions: list = []
    monkeypatch.setattr(
        cli.engine, "run_turn", run_turn or (lambda repl, items: turns.append(items))
    )
    monkeypatch.setattr(cli.engine, "maybe_auto_compact", compactions.append)
    repl = cli.engine.Repl(
        SimpleNamespace(), Settings(), StatelessState(), SessionUsage()
    )
    if prepare is not None:
        prepare(repl)
    cli._repl_loop(repl)
    return repl, turns, compactions


def test_a_typed_line_becomes_one_turn_then_compacts(monkeypatch):
    repl, turns, compactions = _loop(monkeypatch, ["what time is it"])
    assert turns == [[{"role": "user", "content": "what time is it"}]]
    assert repl.transcript == [("you", "what time is it")]
    assert len(compactions) == 1  # between turns, never inside one


def test_a_line_holding_half_a_character_is_sent_and_kept_with_it_marked(monkeypatch):
    # a program's JSON can carry one; it encodes neither into a request nor into /save's file
    repl, turns, _ = _loop(monkeypatch, ["half \ud83d"])
    assert (turns[0][0]["content"], repl.transcript) == ("half ?", [("you", "half ?")])


def test_queued_attachments_ride_the_next_message_and_are_cleared(monkeypatch):
    part = {"type": "input_image", "image_url": "data:image/png;base64,AA"}
    repl, turns, _ = _loop(
        monkeypatch, ["look at this"], prepare=lambda r: r.attachments.append(part)
    )
    assert turns[0][0]["content"][1] == part
    assert repl.attachments == []  # never sent a second time


def test_blank_lines_are_not_turns(monkeypatch):
    _, turns, compactions = _loop(monkeypatch, ["", "   ", "\t"])
    assert turns == [] and compactions == []


def test_ctrl_c_at_the_prompt_continues_and_eof_ends_it(monkeypatch):
    _, turns, _ = _loop(monkeypatch, [KeyboardInterrupt(), "after the interrupt"])
    assert turns == [[{"role": "user", "content": "after the interrupt"}]]


def test_exit_ends_the_loop_without_reading_further(monkeypatch):
    _, turns, _ = _loop(monkeypatch, ["/exit", "never reached"])
    assert turns == []


def test_a_command_that_raises_does_not_end_the_session(monkeypatch, capsys):
    def boom(repl, line):
        raise ZeroDivisionError("bad handler")

    monkeypatch.setattr(cli.commands, "handle", boom)
    _, turns, _ = _loop(monkeypatch, ["/whatever", "still alive"])
    assert turns == [[{"role": "user", "content": "still alive"}]]
    assert "unexpected error: ZeroDivisionError" in capsys.readouterr().out


def test_a_second_ctrl_c_inside_a_command_does_not_end_the_session(monkeypatch, capsys):
    # handle reports the first; one landing in its own cleanup, the settings write among it, leaves handle
    def interrupted(repl, line):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.commands, "handle", interrupted)
    try:
        _, turns, _ = _loop(monkeypatch, ["/compact", "still alive"])
    except KeyboardInterrupt:
        pytest.fail("a Ctrl+C inside a command left the loop")
    assert turns == [[{"role": "user", "content": "still alive"}]]
    assert "command interrupted" in capsys.readouterr().out


def test_a_byte_stdin_cannot_decode_is_marked_and_costs_no_line(harness, monkeypatch):
    # decoded strictly it raises out of input(), and every line read in the same chunk goes with it
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"one\ncaf\xe9\nlast\n"), encoding="utf-8"))
    monkeypatch.setattr(cli, "_repl_loop", harness.real_loop)
    cli.main([])
    assert [items[0]["content"] for _, items in harness.turns] == ["one", "caf\ufffd", "last"]


def test_a_turn_that_raises_does_not_end_the_session(monkeypatch, capsys):
    seen = []

    def boom(repl, items):
        seen.append(items)
        raise RuntimeError("turn exploded")

    _loop(monkeypatch, ["one", "two"], run_turn=boom)
    assert len(seen) == 2  # the line after the crash still ran
    assert capsys.readouterr().out.count("unexpected error: RuntimeError") == 2


def test_ctrl_c_between_the_line_and_its_turn_is_caught_too(monkeypatch, capsys):
    # the gap after input() returns and before the turn starts is still the turn's, never minx's end
    real = cli.content.user_message
    interrupts = [KeyboardInterrupt()]

    def user_message(text, attachments):
        if interrupts:
            raise interrupts.pop()
        return real(text, attachments)

    monkeypatch.setattr(cli.content, "user_message", user_message)
    _, turns, _ = _loop(monkeypatch, ["one", "two"])
    assert turns == [[{"role": "user", "content": "two"}]]
    assert "turn interrupted" in capsys.readouterr().out


def test_ctrl_c_during_a_turn_is_caught_and_the_loop_survives(monkeypatch, capsys):
    seen = []

    def interrupted(repl, items):
        seen.append(items)
        raise KeyboardInterrupt

    _loop(monkeypatch, ["one", "two"], run_turn=interrupted)
    assert len(seen) == 2
    assert capsys.readouterr().out.count("turn interrupted") == 2
