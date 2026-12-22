"""Saved settings: what a live change writes, what the next start applies, and what never reaches the file."""

import json
import math
import os
import stat
from types import SimpleNamespace

import pytest

from minx import cli, commands, saved, ui
from minx.core import engine
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import (
    AUTO_COMPACT_RANGE,
    STALL_NOTICE_RANGE,
    TEMPERATURE_RANGE,
    TOP_P_RANGE,
    McpServer,
    Settings,
)
from minx.tools import executors, usertools


def _answers_tool_creation(monkeypatch, tmp_path, settings) -> bool:
    """Whether create_tool's gate is answered unasked under settings, asked of executors as a turn asks it."""
    usertools.configure(tmp_path / "tools")
    answered: list[bool] = []
    monkeypatch.setattr(ui, "show_block", lambda body, title: None)
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: answered.append(auto_yes) or False)
    arguments = json.dumps({
        "name": "t", "description": "d", "parameters_json": '{"type": "object"}',
        "python_code": "def run(args):\n    return ''\n",
    })
    executors._execute(SimpleNamespace(type="function_call", call_id="c", name="create_tool", arguments=arguments), settings)
    return answered == [True]


def _started(tmp_path, argv=()):
    """What main() does: the file applied, the switches over it, and that taken as the starting point."""
    store = saved.Saved(tmp_path)
    base = Settings()
    problems = store.load(base)
    settings = cli.build_settings(cli.parse_args(list(argv)), base)
    store.track(settings)
    return store, settings, problems


def _repl(tmp_path, argv=()):
    store, settings, _ = _started(tmp_path, argv)
    client = SimpleNamespace(models=SimpleNamespace(retrieve=lambda model: None))  # /model asks it first
    return engine.Repl(client, settings, StatelessState(), SessionUsage(), saved=store)


def _file(store):
    return json.loads(store.path.read_text())


def test_nothing_saved_yet_changes_nothing(tmp_path):
    store, settings, problems = _started(tmp_path)
    assert problems == [] and store.values == {}
    assert saved.snapshot(settings) == saved.snapshot(Settings())
    store.sync(settings)
    assert not store.path.exists()  # no change, no file


def test_a_live_change_is_saved_and_the_next_start_applies_it(tmp_path):
    store, settings, _ = _started(tmp_path)
    settings.effort = "high"
    settings.temperature = 0.5
    settings.image.size = "1024x1024"
    settings.enable_tool("code_interpreter")
    server = McpServer(label="lab", url="https://x", authorization="tok", require_approval="never")
    settings.mcp_servers.append(server)
    settings.vector_store_ids.append("vs_1")
    store.sync(settings)
    assert _file(store) == {
        "effort": "high",
        "temperature": 0.5,
        "image.size": "1024x1024",
        "tool.shell": False,
        "tool.code_interpreter": True,
        "mcp.lab": {"url": "https://x", "authorization": "tok", "require_approval": "never"},
        "vector_store.vs_1": True,
    }

    _, restarted, problems = _started(tmp_path)
    assert problems == []
    assert restarted.effort == "high" and restarted.temperature == 0.5
    assert restarted.image.size == "1024x1024"
    assert "code_interpreter" in restarted.enabled_tools and "shell" not in restarted.enabled_tools
    assert restarted.mcp_servers == [server]
    assert restarted.vector_store_ids == ["vs_1"]


def test_the_file_is_owner_only_since_tokens_ride_it(tmp_path):
    store, settings, _ = _started(tmp_path)
    settings.mcp_servers.append(McpServer(label="lab", url="https://x", authorization="secret"))
    store.sync(settings)
    assert store.path.stat().st_mode & 0o777 == stat.S_IRUSR | stat.S_IWUSR
    assert [p.name for p in tmp_path.iterdir()] == ["settings.json"]  # no temp file left behind


def test_switches_are_never_saved(tmp_path):
    store, settings, _ = _started(tmp_path, [
        "--model", "gpt-5.4", "--tool", "shell=off", "--mcp", "lab=https://x",
        "--vector-store", "vs_9", "--auto",
    ])
    settings.effort = "low"
    settings.enabled_tools.discard("web_search")
    settings.mcp_servers.append(McpServer(label="live", url="https://y"))
    store.sync(settings)
    # one entry per tool, server and store, so a live change to a list never carries the launch's own entries along
    assert _file(store) == {
        "effort": "low",
        "tool.web_search": False,
        "mcp.live": {"url": "https://y", "authorization": None, "require_approval": "always"},
        "tool.mcp": True,
    }


def test_a_live_change_holds_at_the_next_start_whatever_this_launchs_switches_hid(tmp_path):
    # the switch had already set the group or the rival, so the command's own change to it never shows as one
    for name, saved_first, argv, line, on, off in (
        ("server", {}, ["--mcp", "lab=https://x"], "/mcp add live https://y", "mcp", None),
        ("store", {}, ["--vector-store", "vs_9"], "/files store vs_1", "file_search", None),
        ("shell", {"tool.shell": False, "tool.code_interpreter": True}, ["--tool", "code_interpreter=off"],
         "/tool shell on", "shell", "code_interpreter"),
        ("container", {}, ["--tool", "shell=off"], "/tool code_interpreter on", "code_interpreter", "shell"),
    ):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "settings.json").write_text(json.dumps(saved_first))
        commands.handle(_repl(folder, argv), line)
        _, restarted, problems = _started(folder)
        assert problems == [] and on in restarted.enabled_tools and off not in restarted.enabled_tools, name


def test_a_group_turned_off_stays_off_with_its_server_saved(tmp_path):
    repl = _repl(tmp_path)
    commands.handle(repl, "/mcp add lab https://x")
    commands.handle(repl, "/tool mcp off")
    _, restarted, _ = _started(tmp_path)
    assert [server.label for server in restarted.mcp_servers] == ["lab"] and "mcp" not in restarted.enabled_tools


def test_a_saved_value_survives_a_launch_that_overrides_it(tmp_path):
    store, settings, _ = _started(tmp_path)
    settings.model = "gpt-5.4"
    store.sync(settings)
    store, settings, _ = _started(tmp_path, ["--model", "gpt-5.5"])
    assert settings.model == "gpt-5.5"
    settings.stats = True
    store.sync(settings)
    assert _file(store) == {"model": "gpt-5.4", "stats": True}


def test_a_value_set_back_to_its_default_leaves_the_file(tmp_path):
    store, settings, _ = _started(tmp_path)
    settings.effort = "high"
    settings.stats = True
    store.sync(settings)
    settings.effort = Settings().effort
    store.sync(settings)
    assert _file(store) == {"stats": True}
    settings.stats = False
    store.sync(settings)
    assert not store.path.exists()  # nothing left to save


def test_removing_a_saved_server_removes_it_from_the_file(tmp_path):
    store, settings, _ = _started(tmp_path)
    settings.mcp_servers += [McpServer(label="a", url="https://a"), McpServer(label="b", url="https://b")]
    store.sync(settings)
    store, settings, _ = _started(tmp_path)
    settings.mcp_servers = [s for s in settings.mcp_servers if s.label != "a"]
    store.sync(settings)
    assert list(_file(store)) == ["mcp.b"]


def test_saved_entries_keep_their_order(tmp_path):
    store, settings, _ = _started(tmp_path)
    for store_id in ("vs_z", "vs_a"):
        settings.vector_store_ids.append(store_id)
        store.sync(settings)
    _, restarted, _ = _started(tmp_path)
    assert restarted.vector_store_ids == ["vs_z", "vs_a"]  # uploads go to the first store, so order matters


def test_bad_entries_warn_and_are_skipped(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({
        "model": "gpt-5.4",
        "effort": "extreme",
        "temperature": 9,
        "top_p": float("nan"),
        "stats": "yes",
        "image.model": " ",
        "tool.warp": True,
        "mcp.lab": {"url": ""},
        "mcp.docs": {"url": " ", "authorization": None, "require_approval": "always"},
        "mcp. ": {"url": "https://x", "authorization": None, "require_approval": "always"},
        "vector_store.vs_1": "yes",
        "vector_store. ": True,
        "nonsense": 1,
    }))
    store, settings, problems = _started(tmp_path)
    defaults = Settings()
    assert settings.model == "gpt-5.4"
    assert settings.effort == defaults.effort
    assert settings.temperature is None and settings.top_p is None and settings.stats is False
    assert settings.enabled_tools == defaults.enabled_tools
    assert settings.mcp_servers == [] and settings.vector_store_ids == []
    assert len(problems) == 12 and all("skipped" in problem for problem in problems)
    settings.stats = True
    store.sync(settings)
    assert _file(store) == {"model": "gpt-5.4", "stats": True}  # the next save drops what was skipped


def test_an_unusable_file_warns_and_the_next_save_replaces_it(tmp_path):
    path = tmp_path / "settings.json"
    for raw, said in (
        (b"{not json", "not valid JSON"),
        (b"[1, 2]", "does not hold a JSON object"),
        (b"\xff\xfe", "not read"),
    ):
        path.write_bytes(raw)
        store, settings, problems = _started(tmp_path)
        assert len(problems) == 1 and said in problems[0]
        assert saved.snapshot(settings) == saved.snapshot(Settings())
    settings.effort = "low"
    store.sync(settings)
    assert _file(store) == {"effort": "low"}


def test_every_settings_command_saves_its_change(tmp_path):
    repl = _repl(tmp_path)
    for line in (
        "/model gpt-5.4", "/effort high", "/set temperature 0.3", "/tool news off",
        "/image quality high", "/stats on", "/files store vs_1",
    ):
        commands.handle(repl, line)
    assert _file(repl.saved) == {
        "model": "gpt-5.4",
        "effort": "high",
        "temperature": 0.3,
        "tool.news": False,
        "image.quality": "high",
        "stats": True,
        "tool.file_search": True,
        "vector_store.vs_1": True,
    }


@pytest.mark.parametrize(
    ("line", "key", "value"),
    [
        ("/verbosity high", "verbosity", "high"),
        ("/summary detailed", "summary", "detailed"),
        ("/reasoning on", "show_reasoning", True),
        ("/system be terse", "instructions", "be terse"),
        ("/json on", "log_json", True),
        ("/set top_p 0.5", "top_p", 0.5),
        ("/set max_output_tokens 256", "max_output_tokens", 256),
        ("/set service_tier flex", "service_tier", "flex"),
        ("/set cache_retention in_memory", "cache_retention", "in_memory"),
        ("/set reasoning_context all_turns", "reasoning_context", "all_turns"),
        ("/set tool_choice none", "tool_choice", "none"),
        ("/set web_context high", "web_context_size", "high"),
        ("/set parallel false", "parallel_tool_calls", False),
        ("/set stall_notice 2.5", "stall_notice_seconds", 2.5),
        ("/set auto_compact 0.5", "auto_compact_threshold", 0.5),
        ("/image model gpt-image-2", "image.model", "gpt-image-2"),
        ("/image size 1024x1024", "image.size", "1024x1024"),
        ("/image format webp", "image.output_format", "webp"),
        ("/image background opaque", "image.background", "opaque"),
        ("/image fidelity high", "image.input_fidelity", "high"),
        # a clear whose result differs from the default is saved too, so saved.py must take what the command clears to
        ("/effort off", "effort", None),
        ("/verbosity off", "verbosity", None),
        ("/set stall_notice off", "stall_notice_seconds", 0.0),
        ("/set auto_compact off", "auto_compact_threshold", 0.0),
    ],
)
def test_each_settings_command_saves_a_value_the_next_start_takes(tmp_path, line, key, value):
    # a command whose setting lacks a key in saved.py, or whose check refuses what the command accepts, fails here
    repl = _repl(tmp_path)
    commands.handle(repl, line)
    assert _file(repl.saved) == {key: value}
    _, restarted, problems = _started(tmp_path)
    assert problems == []
    assert saved.snapshot(restarted)[key] == value


def test_a_bounded_setting_takes_one_range_from_its_switch_set_and_the_file(tmp_path):
    for flag, key, field, (low, high) in (
        ("--temperature", "temperature", "temperature", TEMPERATURE_RANGE),
        ("--top-p", "top_p", "top_p", TOP_P_RANGE),
        ("--stall-notice", "stall_notice", "stall_notice_seconds", STALL_NOTICE_RANGE),
        ("--auto-compact", "auto_compact", "auto_compact_threshold", AUTO_COMPACT_RANGE),
    ):
        inside = [low] if high is None else [low, high]
        outside = [math.nextafter(low, -math.inf)] + ([] if high is None else [math.nextafter(high, math.inf)])
        for value in inside + outside:
            try:
                switched = getattr(cli.build_settings(cli.parse_args([f"{flag}={value!r}"])), field) == value
            except ValueError:
                switched = False
            repl = engine.Repl(SimpleNamespace(), Settings(), StatelessState(), SessionUsage())
            commands.handle(repl, f"/set {key} {value!r}")
            typed = getattr(repl.settings, field) == value
            (tmp_path / "settings.json").write_text(json.dumps({field: value}))
            _, loaded, problems = _started(tmp_path)
            filed = getattr(loaded, field) == value and not problems
            assert (switched, typed, filed) == ((value in inside),) * 3, (field, value)


def test_a_failed_write_warns_and_the_next_command_saves_it(tmp_path, monkeypatch, capsys):
    repl = _repl(tmp_path)
    write = saved.Saved._write

    def fail(self, values):
        raise OSError("disk full")

    monkeypatch.setattr(saved.Saved, "_write", fail)
    commands.handle(repl, "/effort low")
    assert "settings not saved: disk full" in capsys.readouterr().out
    assert repl.settings.effort == "low"  # the session keeps the change
    monkeypatch.setattr(saved.Saved, "_write", write)
    commands.handle(repl, "/stats on")
    assert _file(repl.saved) == {"effort": "low", "stats": True}


def test_auto_toggles_answers_tool_creation_and_is_saved(tmp_path, monkeypatch, capsys):
    repl = _repl(tmp_path)
    assert not _answers_tool_creation(monkeypatch, tmp_path, repl.settings)
    commands.handle(repl, "/auto")
    assert repl.settings.auto is True and _answers_tool_creation(monkeypatch, tmp_path, repl.settings)
    assert _file(repl.saved) == {"auto": True}
    assert "auto on" in capsys.readouterr().out
    commands.handle(repl, "/auto off")
    assert repl.settings.auto is False and not _answers_tool_creation(monkeypatch, tmp_path, repl.settings)
    assert not repl.saved.path.exists()
    commands.handle(repl, "/auto on")
    commands.handle(repl, "/auto maybe")
    assert repl.settings.auto is True
    assert "usage: /auto" in capsys.readouterr().out
    _, restarted, _ = _started(tmp_path)
    assert restarted.auto is True


def test_auto_off_leaves_yes_as_launched(tmp_path, monkeypatch, capsys):
    repl = _repl(tmp_path, ["--yes", "--auto"])
    commands.handle(repl, "/auto off")
    assert repl.settings.auto is False and repl.settings.yes is True
    assert not _answers_tool_creation(monkeypatch, tmp_path, repl.settings)  # --yes stops short of tool creation
    assert "--yes still approves" in capsys.readouterr().out
    assert not repl.saved.path.exists()  # off is the default, so there is nothing to save


def test_set_reset_restores_the_defaults_and_clears_the_file(tmp_path, monkeypatch):
    repl = _repl(tmp_path, ["--effort", "low", "--yes"])
    for line in (
        "/model gpt-5.4", "/tool code_interpreter on", "/mcp add lab https://x auth tok",
        "/files store vs_1", "/auto on",
    ):
        commands.handle(repl, line)
    assert repl.saved.path.exists() and _answers_tool_creation(monkeypatch, tmp_path, repl.settings)
    commands.handle(repl, "/set reset")
    assert not repl.saved.path.exists()
    assert saved.snapshot(repl.settings) == saved.snapshot(Settings())  # the launch's --effort included
    assert repl.settings.yes is True  # launch-only settings stay as launched
    assert not _answers_tool_creation(monkeypatch, tmp_path, repl.settings)
    commands.handle(repl, "/stats on")
    assert _file(repl.saved) == {"stats": True}  # saving goes on from the defaults


def test_set_reset_says_whether_there_was_a_file(tmp_path, capsys):
    repl = _repl(tmp_path)
    commands.handle(repl, "/set reset")
    assert "no settings.json to delete" in capsys.readouterr().out
    commands.handle(repl, "/stats on")
    commands.handle(repl, "/set reset")
    assert "settings.json deleted" in capsys.readouterr().out


def test_a_reset_whose_delete_fails_changes_nothing(tmp_path, monkeypatch, capsys):
    # resetting first and failing to delete after would leave the session and the file disagreeing
    repl = _repl(tmp_path)
    commands.handle(repl, "/effort low")

    def refuse(self, missing_ok=False):
        raise PermissionError("read-only folder")

    monkeypatch.setattr(saved.Path, "unlink", refuse)
    commands.handle(repl, "/set reset")
    assert repl.settings.effort == "low"
    assert _file(repl.saved) == {"effort": "low"}
    assert "read-only folder" in capsys.readouterr().out


def test_a_write_that_fails_commits_nothing(tmp_path, monkeypatch):
    # a failed write keeps the saved entries as the file holds them, or a later sync could see no change and drop one
    store, settings, _ = _started(tmp_path)
    settings.effort = "high"
    store.sync(settings)
    write = saved.Saved._write

    def fail(self, values):
        raise OSError("disk full")

    monkeypatch.setattr(saved.Saved, "_write", fail)
    settings.effort = Settings().effort
    with pytest.raises(OSError, match="disk full"):
        store.sync(settings)
    assert store.values == {"effort": "high"}  # the file still holds it, so the state says so
    monkeypatch.setattr(saved.Saved, "_write", write)
    settings.effort = "high"
    store.sync(settings)
    assert _file(store) == {"effort": "high"}


def test_the_file_is_synced_before_it_replaces_the_old_one(tmp_path, monkeypatch):
    store, settings, _ = _started(tmp_path)
    order = []
    fsync, replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: order.append("fsync") or fsync(fd))
    monkeypatch.setattr(os, "replace", lambda src, dst: order.append("replace") or replace(src, dst))
    settings.stats = True
    store.sync(settings)
    assert order == ["fsync", "replace"]  # a crash between the two must not leave an empty file in its place


def test_numbers_past_float_range_and_below_the_token_floor_are_skipped(tmp_path):
    (tmp_path / "settings.json").write_text('{"temperature": 1' + "0" * 400 + ', "max_output_tokens": 15}')
    _, settings, problems = _started(tmp_path)
    assert settings.temperature is None and settings.max_output_tokens is None
    assert len(problems) == 2
    assert "within float range" in problems[0] and "at least 16" in problems[1]


def test_scale_from_an_old_file_is_skipped_with_the_standard_warning(tmp_path):
    (tmp_path / "settings.json").write_text('{"service_tier": "scale"}')
    _, settings, problems = _started(tmp_path)
    assert settings.service_tier is None
    assert len(problems) == 1 and "service_tier skipped" in problems[0]
