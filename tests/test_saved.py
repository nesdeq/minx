"""Saved settings: what a live change writes, what the next start applies, and what never reaches the file."""

import json
import stat

from minx import cli, commands, saved
from minx.core import engine
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import McpServer, Settings
from minx.tools import usertools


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
    return engine.Repl(None, settings, StatelessState(), SessionUsage(), saved=store)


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
    }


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
        "tool.warp": True,
        "mcp.lab": {"url": ""},
        "vector_store.vs_1": "yes",
        "nonsense": 1,
    }))
    store, settings, problems = _started(tmp_path)
    defaults = Settings()
    assert settings.model == "gpt-5.4"
    assert settings.effort == defaults.effort
    assert settings.temperature is None and settings.top_p is None and settings.stats is False
    assert settings.enabled_tools == defaults.enabled_tools
    assert settings.mcp_servers == [] and settings.vector_store_ids == []
    assert len(problems) == 8 and all("skipped" in problem for problem in problems)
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


def test_a_failed_write_warns_and_the_next_command_saves_it(tmp_path, monkeypatch, capsys):
    repl = _repl(tmp_path)
    write = saved.Saved._write

    def fail(self):
        raise OSError("disk full")

    monkeypatch.setattr(saved.Saved, "_write", fail)
    commands.handle(repl, "/effort low")
    assert "settings not saved: disk full" in capsys.readouterr().out
    assert repl.settings.effort == "low"  # the session keeps the change
    monkeypatch.setattr(saved.Saved, "_write", write)
    commands.handle(repl, "/stats on")
    assert _file(repl.saved) == {"effort": "low", "stats": True}


def test_auto_toggles_answers_tool_creation_and_is_saved(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(usertools, "_auto", False)
    repl = _repl(tmp_path)
    commands.handle(repl, "/auto")
    assert repl.settings.auto is True and usertools._auto is True
    assert _file(repl.saved) == {"auto": True}
    assert "auto on" in capsys.readouterr().out
    commands.handle(repl, "/auto off")
    assert repl.settings.auto is False and usertools._auto is False
    assert not repl.saved.path.exists()
    commands.handle(repl, "/auto on")
    commands.handle(repl, "/auto maybe")
    assert repl.settings.auto is True
    assert "usage: /auto" in capsys.readouterr().out
    _, restarted, _ = _started(tmp_path)
    assert restarted.auto is True


def test_auto_off_leaves_yes_as_launched(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(usertools, "_auto", False)
    repl = _repl(tmp_path, ["--yes", "--auto"])
    commands.handle(repl, "/auto off")
    assert repl.settings.auto is False and repl.settings.yes is True
    assert "--yes still approves" in capsys.readouterr().out
    assert not repl.saved.path.exists()  # off is the default, so there is nothing to save


def test_set_reset_restores_the_defaults_and_clears_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(usertools, "_auto", False)
    repl = _repl(tmp_path, ["--effort", "low", "--yes"])
    for line in (
        "/model gpt-5.4", "/tool code_interpreter on", "/mcp add lab https://x auth tok",
        "/files store vs_1", "/auto on",
    ):
        commands.handle(repl, line)
    assert repl.saved.path.exists() and usertools._auto is True
    commands.handle(repl, "/set reset")
    assert not repl.saved.path.exists()
    assert saved.snapshot(repl.settings) == saved.snapshot(Settings())  # the launch's --effort included
    assert repl.settings.yes is True  # launch-only settings stay as launched
    assert usertools._auto is False
    commands.handle(repl, "/stats on")
    assert _file(repl.saved) == {"stats": True}  # saving goes on from the defaults
