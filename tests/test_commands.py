"""Slash-command dispatch: every handler mutates live session state, so a
validator that accepts a bad value corrupts the request shape for the rest of
the session. Bad input must warn and leave settings untouched."""

from types import SimpleNamespace

from minx import commands, memory
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import DEFAULT_MODEL, MODEL_DATA_VERIFIED, Settings


def _repl(state=None):
    return SimpleNamespace(
        settings=Settings(),
        state=state or StatelessState(),
        client=None,
        transcript=[],
        attachments=[],
        usage=SessionUsage(),
        last_context_tokens=0,
        compact_pending=False,
        log_path=None,
    )


class _FakeBackend:
    def __init__(self):
        self.saved = []

    def digest(self):
        return "- reloaded fact"

    def search(self, query, max_results):
        return [f"hit {query}"]

    def recent(self, max_results):
        return ["newest"]

    def save(self, text, core, replaces=None):
        self.saved.append((text, core, replaces))
        return "saved"

    def entries(self):
        return ["one"]

    def forget(self, target):
        return "deleted 1 memory"


# -- dispatch ----------------------------------------------------------------


def test_unknown_command_warns_and_continues(capsys):
    assert commands.handle(_repl(), "/bogus") is True
    assert "unknown command" in capsys.readouterr().out


def test_exit_and_quit_stop_the_repl():
    assert commands.handle(_repl(), "/exit") is False
    assert commands.handle(_repl(), "/quit") is False


def test_os_errors_are_reported_not_raised(capsys):
    repl = _repl()
    assert commands.handle(repl, "/attach /no/such/file.png") is True
    assert "✗" in capsys.readouterr().out
    assert repl.attachments == []


def test_unknown_home_directory_is_reported_not_raised(capsys):
    # Path.expanduser raises RuntimeError for an unknown ~user, which is in none
    # of the usual except clauses; a typo must not end the session.
    repl = _repl()
    for line in ("/attach ~nosuchuser123456xyz/x.png", "/save ~nosuchuser123456xyz/t.txt"):
        assert commands.handle(repl, line) is True
    assert "✗" in capsys.readouterr().out


def test_set_refuses_nonfinite_and_out_of_range_numbers(capsys):
    # A nan threshold is worse than a wrong one: every comparison against it is
    # False, so maybe_auto_compact's guards all fall through and it fires always.
    repl = _repl()
    defaults = Settings()
    for line in (
        "/set auto_compact nan",
        "/set auto_compact 5",
        "/set auto_compact -1",
        "/set stall_notice inf",
        "/set temperature nan",
        "/set top_p 3",
    ):
        commands.handle(repl, line)
    assert repl.settings.auto_compact_threshold == defaults.auto_compact_threshold
    assert repl.settings.stall_notice_seconds == defaults.stall_notice_seconds
    assert repl.settings.temperature is None and repl.settings.top_p is None
    assert capsys.readouterr().out.count("!") >= 6


# -- choice and bool setters --------------------------------------------------


def test_effort_set_clear_and_reject(capsys):
    repl = _repl()
    commands.handle(repl, "/effort high")
    assert repl.settings.effort == "high"
    commands.handle(repl, "/effort off")
    assert repl.settings.effort is None
    commands.handle(repl, "/effort bogus")
    assert repl.settings.effort is None  # unchanged
    assert "expected one of" in capsys.readouterr().out


def test_summary_is_not_clearable(capsys):
    repl = _repl()
    commands.handle(repl, "/summary off")
    assert repl.settings.summary == "auto"  # off is rejected, not cleared
    assert "expected one of" in capsys.readouterr().out


def test_reasoning_and_stats_toggles():
    repl = _repl()
    commands.handle(repl, "/reasoning on")
    assert repl.settings.show_reasoning is True
    commands.handle(repl, "/reasoning off")
    assert repl.settings.show_reasoning is False
    commands.handle(repl, "/stats on")
    assert repl.settings.stats is True


# -- model ----------------------------------------------------------------------


def test_model_bare_prints_verification_date(capsys):
    commands.handle(_repl(), "/model")
    out = capsys.readouterr().out
    assert DEFAULT_MODEL in out and MODEL_DATA_VERIFIED in out


def test_model_switch_notes_missing_data(capsys):
    repl = _repl()
    commands.handle(repl, "/model mystery-9000")
    assert repl.settings.model == "mystery-9000"
    out = capsys.readouterr().out
    assert "no local price data" in out and "no context-window data" in out


# -- /set validation table -----------------------------------------------------


def test_set_accepts_and_clears_values():
    repl = _repl()
    s = repl.settings
    commands.handle(repl, "/set temperature 0.7")
    assert s.temperature == 0.7
    commands.handle(repl, "/set temperature off")
    assert s.temperature is None
    commands.handle(repl, "/set max_output_tokens 256")
    assert s.max_output_tokens == 256
    commands.handle(repl, "/set service_tier flex")
    assert s.service_tier == "flex"
    commands.handle(repl, "/set cache_retention in_memory")
    assert s.cache_retention == "in_memory"
    commands.handle(repl, "/set reasoning_context all_turns")
    assert s.reasoning_context == "all_turns"
    commands.handle(repl, "/set tool_choice none")
    assert s.tool_choice == "none"
    commands.handle(repl, "/set web_context high")
    assert s.web_context_size == "high"
    commands.handle(repl, "/set parallel false")
    assert s.parallel_tool_calls is False
    commands.handle(repl, "/set parallel off")
    assert s.parallel_tool_calls is None
    commands.handle(repl, "/set stall_notice off")
    assert s.stall_notice_seconds == 0.0
    commands.handle(repl, "/set auto_compact 0.5")
    assert s.auto_compact_threshold == 0.5


def test_set_warns_on_a_value_the_model_narrows(capsys):
    # a narrowed value is warned about, never refused: the vocabulary is valid
    # and only the model in use decides, so the write still lands
    repl = _repl()
    commands.handle(repl, "/set cache_retention in_memory")
    assert repl.settings.cache_retention == "in_memory"
    assert "rejected by gpt-5.5 and later" in capsys.readouterr().out
    commands.handle(repl, "/set service_tier ultrafast")
    assert repl.settings.service_tier == "ultrafast"
    assert "access-controlled" in capsys.readouterr().out


def test_set_rejects_bad_values(capsys):
    repl = _repl()
    s = repl.settings
    for line in (
        "/set service_tier gold",
        "/set cache_retention forever",
        "/set reasoning_context sometimes",
        "/set tool_choice maybe",
        "/set web_context huge",
        "/set parallel yes",
        "/set temperature warm",
        "/set nonsense 1",
    ):
        commands.handle(repl, line)
    defaults = Settings()
    assert s.service_tier == defaults.service_tier
    assert s.cache_retention == defaults.cache_retention
    assert s.reasoning_context == defaults.reasoning_context
    assert s.tool_choice == defaults.tool_choice
    assert s.web_context_size == defaults.web_context_size
    assert s.parallel_tool_calls == defaults.parallel_tool_calls
    assert s.temperature == defaults.temperature
    assert capsys.readouterr().out.count("!") >= 8  # every one warned


def test_set_warns_when_sampling_is_ignored(capsys):
    repl = _repl()  # default effort high: temperature will not be sent
    commands.handle(repl, "/set temperature 0.5")
    assert "honored only at reasoning effort none" in capsys.readouterr().out


# -- tools --------------------------------------------------------------------


def test_tool_toggle_and_rival_displacement(capsys):
    repl = _repl()
    commands.handle(repl, "/tool shell")  # on by default: toggles off
    assert "shell" not in repl.settings.enabled_tools
    commands.handle(repl, "/tool shell on")
    assert "shell" in repl.settings.enabled_tools
    commands.handle(repl, "/tool code_interpreter on")
    assert "code_interpreter" in repl.settings.enabled_tools
    assert "shell" not in repl.settings.enabled_tools
    assert "shell disabled" in capsys.readouterr().out


def test_tool_rejects_unknown_group(capsys):
    repl = _repl()
    before = set(repl.settings.enabled_tools)
    commands.handle(repl, "/tool warp on")
    assert repl.settings.enabled_tools == before
    assert "usage:" in capsys.readouterr().out


def test_tool_rm_unknown_usertool_warns(capsys):
    commands.handle(_repl(), "/tool rm ghost")
    assert "no user tool" in capsys.readouterr().out


# -- image --------------------------------------------------------------------


def test_image_settings_paths():
    repl = _repl()
    img = repl.settings.image
    commands.handle(repl, "/image size 1024x1024")
    assert img.size == "1024x1024"
    commands.handle(repl, "/image format webp")
    assert img.output_format == "webp"
    commands.handle(repl, "/image fidelity high")
    assert img.input_fidelity == "high"
    commands.handle(repl, "/image fidelity off")
    assert img.input_fidelity is None
    commands.handle(repl, "/image model gpt-image-2")
    assert img.model == "gpt-image-2"
    commands.handle(repl, "/image model off")
    assert img.model is None


def test_image_rejects_bad_input(capsys):
    repl = _repl()
    img = repl.settings.image
    commands.handle(repl, "/image size huge")
    assert img.size == "auto"
    commands.handle(repl, "/image sharpness max")
    commands.handle(repl, "/image justonearg")
    assert capsys.readouterr().out.count("!") == 3


# -- mcp and files --------------------------------------------------------------


def test_mcp_add_and_rm():
    repl = _repl()
    commands.handle(repl, "/mcp add lab https://x auth tok approve never")
    server = repl.settings.mcp_servers[0]
    assert server.authorization == "tok" and server.require_approval == "never"
    assert "mcp" in repl.settings.enabled_tools
    commands.handle(repl, "/mcp rm lab")
    assert repl.settings.mcp_servers == []
    assert "mcp" not in repl.settings.enabled_tools


def test_files_store_attaches():
    repl = _repl()
    commands.handle(repl, "/files store vs_9")
    assert repl.settings.vector_store_ids == ["vs_9"]
    assert "file_search" in repl.settings.enabled_tools


# -- memory -------------------------------------------------------------------


def test_memory_unavailable_warns(monkeypatch, capsys):
    monkeypatch.setattr(memory, "_backend", None)
    commands.handle(_repl(), "/memory")
    assert "memory backend unavailable" in capsys.readouterr().out


def test_memory_subcommands_route(monkeypatch, capsys):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    repl = _repl()
    commands.handle(repl, "/memory add likes tea")
    assert fake.saved == [("likes tea", False, None)]
    commands.handle(repl, "/memory core name is Q")
    assert fake.saved[-1] == ("name is Q", True, None)
    commands.handle(repl, "/memory reload")
    assert repl.settings.memory_digest == "- reloaded fact"
    commands.handle(repl, "/memory search tea")
    commands.handle(repl, "/memory list")
    out = capsys.readouterr().out
    assert "hit tea" in out and "one" in out and "digest updated" in out


def test_remember_routes_to_add(monkeypatch):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    commands.handle(_repl(), "/remember drinks mate")
    assert fake.saved == [("drinks mate", False, None)]


# -- misc ---------------------------------------------------------------------


def test_new_resets_thread():
    repl = _repl()
    repl.state.history = [{"role": "user", "content": "x"}]
    repl.last_context_tokens = 123
    commands.handle(repl, "/new")
    assert repl.state.history == [] and repl.last_context_tokens == 0


def test_compact_empty_history_short_circuits(capsys):
    commands.handle(_repl(), "/compact")
    assert "history is empty" in capsys.readouterr().out


def test_save_writes_transcript(tmp_path):
    repl = _repl()
    repl.transcript = [("you", "hi"), ("minx", "hello")]
    target = tmp_path / "t.txt"
    commands.handle(repl, f"/save {target}")
    assert target.read_text() == "you: hi\n\nminx: hello\n\n"


def test_json_toggle_and_id(capsys):
    repl = _repl()
    commands.handle(repl, "/json on")
    assert repl.settings.log_json is True
    commands.handle(repl, "/id")
    assert repl.settings.cache_key in capsys.readouterr().out
