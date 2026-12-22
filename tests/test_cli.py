"""cli's own pieces: argv to Settings, the startup warnings, the output link, the job report, readline history and the memory-dir claim."""

import datetime as dt
import json
import os
import re
import sys
import types
from pathlib import Path

import pytest

from minx import cli
from minx.settings import MODEL_DATA_VERIFIED, Settings


def _settings(argv):
    return cli.build_settings(cli.parse_args(argv))


def test_defaults_match_settings_dataclass():
    s = _settings([])
    d = Settings()
    assert s.model == d.model
    assert s.enabled_tools == d.enabled_tools
    assert s.effort == d.effort and s.auto_compact_threshold == d.auto_compact_threshold


def test_cli_is_a_mode_switch_no_setting_reads():
    # the launcher dispatches on it; the parser carries it so --help lists it and the CLI swallows it
    args = cli.parse_args(["--cli", "--effort", "low"])
    assert args.cli is True and args.effort == "low"
    assert cli.parse_args([]).cli is False
    plain, switched = _settings([]), _settings(["--cli"])
    assert switched.model == plain.model and switched.enabled_tools == plain.enabled_tools


def test_core_flags_map():
    s = _settings([
        "--model", "gpt-5.4", "--effort", "high", "--verbosity", "medium",
        "--summary", "detailed", "--reasoning-context", "all_turns",
        "--stall-notice", "2.5", "--auto-compact", "0",
        "--temperature", "0.7", "--top-p", "0.9", "--max-output-tokens", "512",
        "--service-tier", "flex", "--cache-retention", "in_memory",
        "--tool-choice", "required", "--no-parallel-tools",
    ])
    assert s.model == "gpt-5.4" and s.effort == "high" and s.verbosity == "medium"
    assert s.summary == "detailed" and s.reasoning_context == "all_turns"
    assert s.stall_notice_seconds == 2.5
    assert s.auto_compact_threshold == 0.0
    assert s.temperature == 0.7 and s.top_p == 0.9 and s.max_output_tokens == 512
    assert s.service_tier == "flex" and s.cache_retention == "in_memory"
    assert s.tool_choice == "required" and s.parallel_tool_calls is False


def test_narrowed_cache_retention_warns(capsys):
    # in_memory is in the vocabulary but the default model rejects it, so the request would fail at send time
    cli._warn_settings(_settings(["--cache-retention", "in_memory"]))
    assert "rejected by gpt-5.5 and later" in capsys.readouterr().out
    cli._warn_settings(_settings(["--cache-retention", "24h"]))
    assert "rejected" not in capsys.readouterr().out


def test_narrow_values_warn_whichever_way_they_arrived(capsys):
    # a value from settings.json fails at send time as surely as one from a switch
    base = Settings()
    base.service_tier = "ultrafast"
    cli._warn_settings(cli.build_settings(cli.parse_args([]), base))
    assert "serves gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra and gpt-6.2-sol only" in capsys.readouterr().out
    cli._warn_settings(Settings())
    assert capsys.readouterr().out == ""  # the built-in defaults never warn


def test_sampling_that_will_not_be_sent_is_said_at_startup(capsys):
    cli._warn_settings(_settings(["--temperature", "0.5"]))
    assert "temperature is sent only at reasoning effort none" in capsys.readouterr().out
    cli._warn_settings(_settings(["--temperature", "0.5", "--effort", "none"]))
    assert "temperature" not in capsys.readouterr().out


def test_empty_text_switches_are_usage_errors():
    # an empty text switch is a usage error, never unset, or the saved or default value would run in its place
    for argv in (
        ["--model", ""], ["--system", "  "], ["--image-model", ""], ["--memory-user", ""],
        ["--out-dir", ""], ["--memory-dir", " "],
    ):
        with pytest.raises(ValueError, match="needs a value"):
            _settings(argv)


def test_an_empty_entry_of_a_repeatable_switch_is_a_usage_error():
    # kept, it rode every request as vector_store_ids [""] or a filter on the domain ""
    for flag in ("--vector-store", "--allow-domain", "--block-domain"):
        with pytest.raises(ValueError, match=f"{flag} needs a value"):
            _settings([flag, "kept.example", flag, ""])


def test_max_output_tokens_holds_the_apis_floor():
    assert _settings(["--max-output-tokens", "16"]).max_output_tokens == 16
    for value in ("15", "0", "-5"):
        with pytest.raises(ValueError, match="at least 16"):
            _settings(["--max-output-tokens", value])


def test_version_prints_and_exits(capsys):
    from minx import __version__

    with pytest.raises(SystemExit) as exited:
        cli.parse_args(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out.strip() == f"minx {__version__}"


def test_a_repeated_mcp_label_keeps_the_later_server(capsys):
    s = _settings(["--mcp", "lab=https://a", "--mcp", "lab=https://b"])
    assert [(m.label, m.url) for m in s.mcp_servers] == [("lab", "https://b")]
    assert "MCP server lab replaced: labels are unique" in capsys.readouterr().out
    assert _settings(["--vector-store", "vs_1", "--vector-store", "vs_1"]).vector_store_ids == ["vs_1"]


def test_system_takes_the_instructions_verbatim():
    assert _settings(["--system", "be terse"]).instructions == "be terse"


def test_tool_toggles_and_rivalry_last_wins():
    s = _settings(["--tool", "code_interpreter"])
    assert "code_interpreter" in s.enabled_tools and "shell" not in s.enabled_tools
    s = _settings(["--tool", "shell", "--tool", "code_interpreter"])
    assert "code_interpreter" in s.enabled_tools and "shell" not in s.enabled_tools
    s = _settings(["--tool", "code_interpreter", "--tool", "shell"])
    assert "shell" in s.enabled_tools and "code_interpreter" not in s.enabled_tools
    s = _settings(["--tool", "shell=off", "--tool", "web_search=off"])
    assert "shell" not in s.enabled_tools and "web_search" not in s.enabled_tools
    # one flag, so the line reads left to right and the last spec decides
    s = _settings(["--tool", "shell=off", "--tool", "shell=on"])
    assert "shell" in s.enabled_tools
    s = _settings(["--tool", "shell", "--tool", "shell=off"])
    assert "shell" not in s.enabled_tools


def test_single_functions_are_withheld_and_offered_again_last_spec_winning():
    assert _settings([]).disabled_functions == set()
    s = _settings(["--function", "read_file=off", "--function", "list_dir=off", "--function", "calc=off"])
    assert s.disabled_functions == {"read_file", "list_dir", "calc"}
    assert "functions" in s.enabled_tools  # get_local_time stays, its group with it
    assert _settings(["--function", "calc=off", "--function", "calc"]).disabled_functions == set()
    assert _settings(["--function", "calc", "--function", "calc=off"]).disabled_functions == {"calc"}
    for spec, why in (("fetch_news=off", "--function expects one of get_local_time, read_file, list_dir, calc, got 'fetch_news'"),
                      ("calc=maybe", "--function calc expects on or off, got 'maybe'")):
        with pytest.raises(ValueError, match=re.escape(why)):
            _settings(["--function", spec])


def test_the_memory_policy_is_replaced_verbatim_and_an_empty_one_is_a_choice():
    assert _settings([]).memory_instructions is None
    assert _settings(["--memory-instructions", " Keep names."]).memory_instructions == " Keep names."
    assert _settings(["--memory-instructions", ""]).memory_instructions == ""  # never the empty-switch usage error


def test_the_compaction_bound_can_be_a_token_count():
    s = _settings(["--auto-compact-tokens", "25000"])
    assert s.auto_compact_tokens == 25_000 and s.auto_compact_threshold == Settings().auto_compact_threshold
    assert _settings([]).auto_compact_tokens is None
    for value in ("0", "-5"):
        with pytest.raises(ValueError, match="at least 1"):
            _settings(["--auto-compact-tokens", value])
    with pytest.raises(SystemExit):
        cli.parse_args(["--auto-compact-tokens", "0.5"])  # a fraction belongs to --auto-compact


def test_client_tools_need_the_bridge_that_answers_them():
    perform = {
        "type": "function", "name": "perform", "description": "d", "strict": True, "terminal": True,
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    }
    declared = json.dumps([perform])
    with pytest.raises(ValueError, match="--client-tools needs --bridge"):
        _settings(["--client-tools", declared])
    assert _settings(["--bridge", "--client-tools", declared]).client_tools == [perform]
    assert _settings(["--bridge"]).client_tools == []
    with pytest.raises(ValueError, match=re.escape("--client-tools[0]: 'calc' collides with a built-in tool")):
        _settings(["--bridge", "--client-tools", json.dumps([{**perform, "name": "calc"}])])


def test_bridge_is_a_mode_switch_the_parser_knows():
    assert cli.parse_args(["--bridge"]).bridge is True
    assert cli.parse_args([]).bridge is False


def test_programmatic_tool_calling_is_off_until_asked_for():
    assert "programmatic_tool_calling" not in _settings([]).enabled_tools
    s = _settings(["--tool", "programmatic_tool_calling"])
    assert "programmatic_tool_calling" in s.enabled_tools
    assert "shell" in s.enabled_tools  # not a rival of anything


def test_service_tier_accepts_fast_and_refuses_scale():
    assert _settings(["--service-tier", "fast"]).service_tier == "fast"
    assert _settings(["--service-tier", "priority"]).service_tier == "priority"
    # every Responses model rejects scale (verified 2026-09-30), so the vocabulary omits it
    with pytest.raises(SystemExit):
        cli.parse_args(["--service-tier", "scale"])


def test_service_tier_ultrafast_is_accepted_and_warned(capsys):
    # four models serve it, so it warns like every other narrow value
    settings = _settings(["--service-tier", "ultrafast"])
    assert settings.service_tier == "ultrafast"
    cli._warn_settings(settings)
    assert "serves gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra and gpt-6.2-sol only" in capsys.readouterr().out


def test_the_gpt_6_2_models_narrow_flex_and_effort_none(capsys):
    cli._warn_settings(_settings(["--service-tier", "flex", "--effort", "none"]))
    out = capsys.readouterr().out
    assert "service_tier=flex is unavailable on gpt-6.2-astra and gpt-6.2-sol" in out
    assert "effort=none is rejected by gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra, gpt-6.2-sol and the pro models" in out


def test_tool_spec_rejects_malformed():
    # "shell=" is what --tool shell=$STATE becomes with STATE unset; read as bare, it would open the group
    for argv in (["--tool", "bogus"], ["--tool", "shell=maybe"], ["--tool", "=off"], ["--tool", "shell="], ["--function", "calc="]):
        with pytest.raises(ValueError):
            _settings(argv)


def test_enable_tool_reports_displacement():
    s = Settings()
    assert s.enable_tool("web_search") is None
    assert s.enable_tool("code_interpreter") == "shell"
    assert s.enable_tool("shell") == "code_interpreter"
    assert s.enable_tool("shell") is None  # enabling again displaces nothing


def test_mcp_spec_parsing():
    s = _settings(["--mcp", "lab=https://x;auth=tok;approve=never"])
    server = s.mcp_servers[0]
    assert (server.label, server.url) == ("lab", "https://x")
    assert server.authorization == "tok" and server.require_approval == "never"
    assert "mcp" in s.enabled_tools


def test_mcp_spec_rejects_malformed():
    for spec in ("no-url-here", "lab=https://x;auth=t;bogus=1", " =https://x", "lab= "):
        with pytest.raises(ValueError):
            _settings(["--mcp", spec])


def test_mcp_spec_keeps_semicolons_that_belong_to_the_url():
    # Only a known option key separates; a ";" inside the url is url.
    s = _settings(["--mcp", "lab=https://x/a;jsessionid=9;auth=tok"])
    server = s.mcp_servers[0]
    assert server.url == "https://x/a;jsessionid=9"
    assert server.authorization == "tok"


def test_nonfinite_and_out_of_range_numbers_are_refused():
    for argv in (
        ["--auto-compact", "nan"],
        ["--auto-compact", "5"],
        ["--auto-compact", "-1"],
        ["--stall-notice", "inf"],
        ["--temperature", "nan"],
        ["--top-p", "3"],
    ):
        with pytest.raises(ValueError):
            _settings(argv)


def test_vector_store_attaches_and_enables():
    s = _settings(["--vector-store", "vs_1", "--vector-store", "vs_2"])
    assert s.vector_store_ids == ["vs_1", "vs_2"]
    assert "file_search" in s.enabled_tools


def test_image_flags_map():
    s = _settings([
        "--image-model", "gpt-image-2", "--image-size", "1024x1024",
        "--image-quality", "high", "--image-format", "webp",
        "--image-background", "opaque", "--image-fidelity", "high",
    ])
    img = s.image
    assert img.model == "gpt-image-2" and img.size == "1024x1024"
    assert img.quality == "high" and img.output_format == "webp"
    assert img.background == "opaque" and img.input_fidelity == "high"


def test_domain_lists_and_web_context():
    s = _settings(["--allow-domain", "a.com", "--block-domain", "b.com",
                   "--web-context", "low"])
    assert s.web_allowed_domains == ["a.com"] and s.web_blocked_domains == ["b.com"]
    assert s.web_context_size == "low"


def test_ci_memory_takes_only_the_container_sizes():
    assert _settings(["--ci-memory", "4g"]).ci_memory_limit == "4g"
    assert _settings([]).ci_memory_limit is None
    with pytest.raises(SystemExit):
        cli.parse_args(["--ci-memory", "2g"])


def test_no_color_turns_color_off_before_anything_prints(monkeypatch, capsys):
    from minx import ui

    monkeypatch.setattr(ui, "_color", True)  # a terminal's color
    with pytest.raises(SystemExit):
        cli.main(["--no-color", "--prompt", ""])  # an empty prompt stops at its usage error, before the memory dir
    assert ui.color_enabled() is False
    out = capsys.readouterr().out
    assert "--prompt needs a value" in out and "\033[" not in out


def test_behavior_flags():
    s = _settings(["--no-usertools", "--yes", "--stats", "--log-json",
                   "--reasoning", "--memory-user", "u9"])
    assert s.usertools is False and s.yes and s.stats and s.log_json
    assert s.show_reasoning is True and s.memory_user == "u9"


def test_auto_flag_answers_every_gate():
    s = _settings(["--auto"])
    assert s.auto is True and s.yes is False  # the gates read auto themselves, so /auto off leaves --yes as launched
    bare = _settings([])
    assert bare.auto is False and bare.yes is False
    assert _settings(["--yes"]).auto is False  # --yes alone never backgrounds the shell


def test_switches_apply_over_the_base_they_are_given():
    base = Settings()
    base.effort, base.model = "low", "gpt-5.4"
    s = cli.build_settings(cli.parse_args(["--model", "gpt-5.5"]), base)
    assert s is base
    assert s.model == "gpt-5.5" and s.effort == "low"  # a switch outranks what it is laid over


def test_flags_are_never_abbreviated():
    # --auto is --auto and nothing else; no prefix may stand in for a longer flag
    args = cli.parse_args(["--auto", "--auto-compact", "0.5"])
    assert args.auto is True and args.auto_compact == 0.5
    for argv in (["--auto", "0.5"], ["--auto-comp", "0.5"], ["--eff", "high"]):
        with pytest.raises(SystemExit):
            cli.parse_args(argv)


def test_output_lands_in_the_days_folder_under_the_memory_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    day = dt.datetime.now().astimezone().strftime("%Y%m%d")
    assert _settings([]).out_dir == tmp_path / ".minx" / "output" / day
    moved = _settings(["--memory-dir", str(tmp_path / "elsewhere")])
    assert moved.out_dir == tmp_path / "elsewhere" / "output" / day
    # only an explicit --out-dir escapes the scheme, and it is taken as given, made absolute
    assert _settings(["--out-dir", "somewhere"]).out_dir == Path.cwd() / "somewhere"


def test_relative_paths_are_made_absolute_where_argv_enters(tmp_path, monkeypatch):
    # children run in the day folder and ~/Offline/MINX resolves its target from ~/Offline, so neither may get a relative path
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    here = Path.cwd()
    s = _settings(["--memory-dir", "store"])
    assert s.memory_dir == here / "store"
    assert s.out_dir.parent == here / "store" / "output"
    assert _settings(["--out-dir", "day"]).out_dir == here / "day"
    cli._link_output(s)
    assert os.readlink(tmp_path / "home" / "Offline" / "MINX") == str(here / "store" / "output")


def test_a_tilde_in_out_dir_is_the_home_folder_as_it_is_in_memory_dir(tmp_path, monkeypatch):
    # after --out-dir= the shell leaves ~ alone; taken literally it would make a folder named ~ where minx starts
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    assert _settings(["--out-dir=~/day"]).out_dir == tmp_path / "home" / "day"
    assert _settings(["--memory-dir=~/store"]).memory_dir == tmp_path / "home" / "store"


def test_link_output_creates_the_symlink(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    s = _settings([])
    cli._link_output(s)
    link = tmp_path / "Offline" / "MINX"
    root = tmp_path / ".minx" / "output"
    assert link.is_symlink() and link.resolve() == root.resolve()
    assert root.is_dir()
    cli._link_output(s)  # idempotent: a second start changes nothing
    assert link.is_symlink() and link.resolve() == root.resolve()


def test_link_output_never_clobbers_what_is_already_there(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    link = tmp_path / "Offline" / "MINX"
    link.parent.mkdir(parents=True)
    (link / "keep").mkdir(parents=True)  # a real directory, not a link
    cli._link_output(_settings([]))
    assert (link / "keep").is_dir() and not link.is_symlink()
    assert "not a symlink" in capsys.readouterr().out

    other = tmp_path / "other"
    other.mkdir()
    (link / "keep").rmdir()
    link.rmdir()
    link.symlink_to(other, target_is_directory=True)
    cli._link_output(_settings([]))
    assert link.resolve() == other.resolve()  # someone else's link stays theirs
    assert "points at" in capsys.readouterr().out


def test_report_jobs_names_the_survivors_and_where_their_logs_are(
    monkeypatch, tmp_path, capsys
):
    settings = _settings(["--out-dir", str(tmp_path)])
    monkeypatch.setattr(cli.jobs, "running", list)
    cli._report_jobs(settings)
    assert capsys.readouterr().out == ""  # nothing detached, nothing to say
    monkeypatch.setattr(cli.jobs, "running", lambda: [object(), object()])
    cli._report_jobs(settings)
    out = capsys.readouterr().out
    assert "2 background job(s) still running" in out
    assert str(tmp_path / "jobs") in out


def test_warn_model_data_unknown_model(capsys):
    s = Settings()
    s.model = "mystery-model"
    cli._warn_model_data(s)
    out = capsys.readouterr().out
    assert "costs will not be estimated" in out
    assert "auto-compact is disarmed" in out
    assert MODEL_DATA_VERIFIED in out


def test_warn_model_data_known_model_is_silent(capsys):
    cli._warn_model_data(Settings())
    assert capsys.readouterr().out == ""


def test_warn_model_data_skips_autocompact_note_when_disabled(capsys):
    s = Settings()
    s.model = "mystery-model"
    s.auto_compact_threshold = 0.0  # user disabled it; nothing to disarm
    cli._warn_model_data(s)
    out = capsys.readouterr().out
    assert "costs will not be estimated" in out
    assert "auto-compact" not in out


class _FakeReadline:
    """Records the readline calls _init_readline / _save_history make."""

    def __init__(self, doc="GNU readline"):
        self.__doc__ = doc
        self.binds = []
        self.read_calls = []
        self.write_calls = []
        self.read_error = None
        self.write_error = None

    def parse_and_bind(self, spec):
        self.binds.append(spec)

    def read_history_file(self, path):
        if self.read_error:
            raise self.read_error
        self.read_calls.append(str(path))

    def write_history_file(self, path):
        if self.write_error:
            raise self.write_error
        self.write_calls.append(str(path))


def _use_readline(monkeypatch, fake):
    monkeypatch.setitem(sys.modules, "readline", fake)  # guard sees it as available
    monkeypatch.setattr(cli, "readline", fake)


def _fake_settings(tmp_path):
    return types.SimpleNamespace(memory_dir=tmp_path)


def test_init_readline_binds_ctrl_r_on_libedit(tmp_path, monkeypatch):
    fake = _FakeReadline("Importing this module enables ... libedit ...")
    _use_readline(monkeypatch, fake)
    path = cli._init_readline(_fake_settings(tmp_path))
    assert fake.binds == ["bind ^R em-inc-search-prev"]
    assert path == tmp_path / "history"


def test_init_readline_binds_ctrl_r_on_gnu(tmp_path, monkeypatch):
    fake = _FakeReadline("Importing this module enables ... GNU readline ...")
    _use_readline(monkeypatch, fake)
    cli._init_readline(_fake_settings(tmp_path))
    assert fake.binds == ["Control-r: reverse-search-history"]


def test_init_readline_loads_existing_history(tmp_path, monkeypatch):
    fake = _FakeReadline("libedit")
    _use_readline(monkeypatch, fake)
    (tmp_path / "history").write_text("prior line\n")
    path = cli._init_readline(_fake_settings(tmp_path))
    assert fake.read_calls == [str(tmp_path / "history")]
    assert path == tmp_path / "history"


def test_init_readline_returns_path_without_existing_file(tmp_path, monkeypatch):
    fake = _FakeReadline("libedit")
    _use_readline(monkeypatch, fake)
    path = cli._init_readline(_fake_settings(tmp_path))
    assert fake.read_calls == []  # nothing to load yet
    assert path == tmp_path / "history"  # still returned so new lines persist


def test_init_readline_none_when_readline_missing(tmp_path, monkeypatch):
    monkeypatch.delitem(sys.modules, "readline", raising=False)
    assert cli._init_readline(_fake_settings(tmp_path)) is None


def test_init_readline_warns_and_returns_none_on_read_error(tmp_path, monkeypatch, capsys):
    fake = _FakeReadline("libedit")
    fake.read_error = OSError("bad history file")
    _use_readline(monkeypatch, fake)
    (tmp_path / "history").write_text("x")
    assert cli._init_readline(_fake_settings(tmp_path)) is None
    assert "input history not loaded" in capsys.readouterr().out


def test_save_history_writes_to_path(tmp_path, monkeypatch):
    fake = _FakeReadline()
    monkeypatch.setattr(cli, "readline", fake)
    cli._save_history(tmp_path / "history")
    assert fake.write_calls == [str(tmp_path / "history")]


def test_save_history_noop_when_path_none(monkeypatch):
    fake = _FakeReadline()
    monkeypatch.setattr(cli, "readline", fake)
    cli._save_history(None)
    assert fake.write_calls == []


def test_save_history_warns_on_write_error(tmp_path, monkeypatch, capsys):
    fake = _FakeReadline()
    fake.write_error = OSError("disk full")
    monkeypatch.setattr(cli, "readline", fake)
    cli._save_history(tmp_path / "history")
    assert "input history not saved" in capsys.readouterr().out


def test_saved_history_is_the_owners_alone(tmp_path, monkeypatch):
    class _Writing(_FakeReadline):
        def write_history_file(self, path):
            path.write_text("secret line\n")
            path.chmod(0o644)  # what a history library might leave

    monkeypatch.setattr(cli, "readline", _Writing())
    cli._save_history(tmp_path / "history")
    assert (tmp_path / "history").stat().st_mode & 0o777 == 0o600


def test_one_minx_per_memory_dir(tmp_path):
    held = cli._claim(tmp_path / "store")
    try:
        with pytest.raises(ValueError, match="in use by another minx"):
            cli._claim(tmp_path / "store")
    finally:
        os.close(held)
    os.close(cli._claim(tmp_path / "store"))  # released with its fd, so the next start takes it


def test_the_claim_clears_readline_temp_files_no_live_minx_owns(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    for name in ("history-08238.tmp", "history-26123.tmp", "history", "notes.tmp"):
        (store / name).write_text("x")
    os.close(cli._claim(store))
    assert sorted(p.name for p in store.iterdir()) == ["history", "lock", "notes.tmp"]


def test_a_new_memory_dir_is_created_private(tmp_path):
    os.close(cli._claim(tmp_path / "fresh"))
    assert (tmp_path / "fresh").stat().st_mode & 0o777 == 0o700
