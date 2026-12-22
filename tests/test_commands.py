"""Slash commands: a handler mutates live session state, so bad input must warn and leave settings untouched."""

import json
import stat
from types import SimpleNamespace

import httpx2
import pytest
from openai import APIError, APIStatusError

from minx import commands, memory
from minx.core import engine
from minx.core.conversation import SessionUsage, StatelessState
from minx.settings import DEFAULT_MODEL, MODEL_DATA_VERIFIED, Settings


class _Models:
    """models.retrieve as the API answers it: any id but the unknown ones."""

    def __init__(self, unknown=()):
        self.unknown = set(unknown)
        self.asked: list[str] = []

    def retrieve(self, model):
        self.asked.append(model)
        if model in self.unknown:
            request = httpx2.Request("GET", f"https://api.openai.com/v1/models/{model}")
            raise APIStatusError("not found", response=httpx2.Response(404, request=request), body=None)


def _warnings(out: str) -> list[str]:
    """The warning lines ui.warn printed, each starting with its "! " mark."""
    return [line for line in out.splitlines() if line.startswith("! ")]


def _repl(state=None):
    return SimpleNamespace(
        settings=Settings(),
        state=state or StatelessState(),
        client=SimpleNamespace(models=_Models()),
        transcript=[],
        attachments=[],
        usage=SessionUsage(),
        last_context_tokens=0,
        compact_pending=False,
        log_path=None,
        saved=None,
    )


class _FakeBackend:
    def __init__(self):
        self.saved = []
        self.forgotten = []

    def digest(self):
        return "- reloaded fact"

    def search(self, query, max_results):
        return [f"hit {query}"]

    def save(self, text, core, replaces=None):
        self.saved.append((text, core, replaces))
        return "saved"

    def entries(self):
        return ["one"]

    def forget(self, target):
        self.forgotten.append(target)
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


def test_unknown_home_directory_is_reported_not_raised(tmp_path, capsys):
    # Path.expanduser raises RuntimeError for an unknown ~user, outside the usual clauses; a typo must not end the session
    repl = _saving_repl(tmp_path)  # a reply for /save, and an output folder that is not the real one
    for line in ("/attach ~nosuchuser123456xyz/x.png", "/save ~nosuchuser123456xyz/t.txt"):
        assert commands.handle(repl, line) is True
    assert sum(line.startswith("✗") for line in capsys.readouterr().out.splitlines()) == 2  # each one reported


def test_an_api_error_or_ctrl_c_inside_a_command_reports_and_keeps_the_session(capsys):
    # the REPL's own net catches Exception only, so a Ctrl+C that left handle would end the session
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses/input_tokens")
    synced = []
    for raised, said in (
        (APIError("boom", request, body=None), "✗ API error: boom"),
        (KeyboardInterrupt(), "! command interrupted"),
    ):
        def count(raised=raised, **_request):
            raise raised

        repl = _repl()
        repl.client = SimpleNamespace(responses=SimpleNamespace(input_tokens=SimpleNamespace(count=count)))
        repl.saved = SimpleNamespace(sync=synced.append)
        try:
            kept = commands.handle(repl, "/tokens")
        except KeyboardInterrupt:
            pytest.fail("a Ctrl+C inside a command left handle")
        assert kept is True
        assert said in capsys.readouterr().out
    assert len(synced) == 2  # settings still sync after a command that failed


def test_set_refuses_nonfinite_and_out_of_range_numbers(capsys):
    # a nan fails every comparison, so maybe_auto_compact's guards would fall through and it would fire every turn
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
    assert len(_warnings(capsys.readouterr().out)) == 6  # one warning per refused line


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
    assert "no price data" in out and "no context-window data" in out
    repl.settings.auto_compact_threshold = 0.0  # off, so a missing window disarms nothing
    commands.handle(repl, "/model mystery-9001")
    out = capsys.readouterr().out
    assert "no price data" in out and "auto-compact" not in out


def test_a_model_the_api_does_not_have_is_never_switched_to(capsys):
    # switched and saved, a typo would fail every turn and the next start with it
    repl = _repl()
    repl.client.models.unknown = {"gpt-5.5-typo", "gpt-image-typo"}
    commands.handle(repl, "/model gpt-5.5-typo")
    assert repl.settings.model == Settings().model
    commands.handle(repl, "/image model gpt-image-typo")
    assert repl.settings.image.model is None
    out = capsys.readouterr().out
    assert out.count("the API has no model") == 2
    commands.handle(repl, "/image model gpt-image-2")
    assert repl.settings.image.model == "gpt-image-2"
    assert repl.client.models.asked == ["gpt-5.5-typo", "gpt-image-typo", "gpt-image-2"]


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
    # a narrowed value warns and still lands: the vocabulary is valid, and only the model in use decides
    repl = _repl()
    commands.handle(repl, "/set cache_retention in_memory")
    assert repl.settings.cache_retention == "in_memory"
    assert "rejected by gpt-5.5 and later" in capsys.readouterr().out
    commands.handle(repl, "/set service_tier ultrafast")
    assert repl.settings.service_tier == "ultrafast"
    assert "serves gpt-6-astra, gpt-6.1-sol, gpt-6.2-astra and gpt-6.2-sol only" in capsys.readouterr().out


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
    assert len(_warnings(capsys.readouterr().out)) == 8  # every one warned, once


def test_set_clears_only_where_off_does_and_takes_default_as_a_service_tier(capsys):
    repl = _repl()
    s = repl.settings
    commands.handle(repl, "/set service_tier default")
    assert s.service_tier == "default"  # a real tier, not a clearing word
    commands.handle(repl, "/set service_tier off")
    assert s.service_tier is None
    commands.handle(repl, "/set web_context low")
    commands.handle(repl, "/set web_context off")
    assert s.web_context_size is None
    for line in ("/set tool_choice off", "/set cache_retention off"):
        commands.handle(repl, line)
    assert s.tool_choice == "auto" and s.cache_retention == "24h"  # neither has an unset state
    assert len(_warnings(capsys.readouterr().out)) == 2


def test_set_auto_compact_says_when_a_token_bound_rules(capsys):
    # --auto-compact-tokens holds in the fraction's place, so a new fraction moves nothing in this launch; off still turns both off
    repl = _repl()
    repl.settings.auto_compact_tokens = 25_000
    commands.handle(repl, "/set auto_compact 0.5")
    assert repl.settings.auto_compact_threshold == 0.5
    assert "! --auto-compact-tokens rules this launch: history compacts at 25,000 tokens" in capsys.readouterr().out
    commands.handle(repl, "/set auto_compact off")
    assert "--auto-compact-tokens" not in capsys.readouterr().out


def test_set_warns_when_sampling_is_not_sent(capsys):
    repl = _repl()  # default effort xhigh: temperature will not be sent
    commands.handle(repl, "/set temperature 0.5")
    assert "temperature is sent only at reasoning effort none" in capsys.readouterr().out
    commands.handle(repl, "/effort off")  # the model default is a reasoning effort too, which rejects sampling
    commands.handle(repl, "/set top_p 0.5")
    assert "top_p is sent only at reasoning effort none" in capsys.readouterr().out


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


def test_tool_takes_only_on_or_off(capsys):
    # a /tool state other than on or off, or an extra word, is a usage error
    repl = _repl()
    before = set(repl.settings.enabled_tools)
    for line in ("/tool code_interpreter maybe", "/tool shell off now"):
        commands.handle(repl, line)
    assert repl.settings.enabled_tools == before
    assert capsys.readouterr().out.count("usage: /tool") == 2


def test_tool_says_when_nothing_changed(capsys):
    repl = _repl()
    commands.handle(repl, "/tool shell on")  # on by default
    out = capsys.readouterr().out
    assert "shell is already on; nothing changed" in out and "cache resets" not in out


def test_toggles_warn_on_a_junk_argument(capsys):
    repl = _repl()
    for command in ("stats", "reasoning", "json"):
        commands.handle(repl, f"/{command} maybe")
        assert f"usage: /{command} [on|off]" in capsys.readouterr().out
    assert repl.settings.stats is False and repl.settings.show_reasoning is False and repl.settings.log_json is False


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
    assert len(_warnings(capsys.readouterr().out)) == 3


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


def test_mcp_add_refuses_empty_parts_and_keeps_labels_unique(capsys):
    repl = _repl()
    commands.handle(repl, '/mcp add "" https://x')
    commands.handle(repl, '/mcp add lab ""')
    assert repl.settings.mcp_servers == []
    assert capsys.readouterr().out.count("usage: /mcp") == 2
    commands.handle(repl, '/mcp add lab https://a auth ""')
    assert repl.settings.mcp_servers[0].authorization is None  # an empty token kept would read as one that is set
    assert "! ignored: auth" in capsys.readouterr().out
    commands.handle(repl, "/mcp rm lab")
    commands.handle(repl, "/mcp add lab https://a")
    commands.handle(repl, "/mcp add lab https://b")
    assert [(s.label, s.url) for s in repl.settings.mcp_servers] == [("lab", "https://b")]
    assert "labels are unique" in capsys.readouterr().out


def test_mcp_rm_of_an_unknown_label_warns(capsys):
    repl = _repl()
    commands.handle(repl, "/mcp rm ghost")
    assert "! no MCP server labeled 'ghost'" in capsys.readouterr().out


def test_bare_mcp_lists_the_servers(capsys):
    repl = _repl()
    commands.handle(repl, "/mcp")
    assert "no MCP servers configured" in capsys.readouterr().out
    commands.handle(repl, "/mcp add lab https://x approve never")
    commands.handle(repl, "/mcp add docs https://d approve maybe")
    out = capsys.readouterr().out
    assert "! ignored: approve" in out and "! ignored: maybe" in out  # a policy outside the vocabulary is no policy
    commands.handle(repl, "/mcp")
    out = capsys.readouterr().out
    assert "lab  https://x  approval=never" in out and "docs  https://d  approval=always" in out


def test_files_store_attaches():
    repl = _repl()
    commands.handle(repl, "/files store vs_9")
    assert repl.settings.vector_store_ids == ["vs_9"]
    assert "file_search" in repl.settings.enabled_tools
    commands.handle(repl, "/files store vs_9")
    assert repl.settings.vector_store_ids == ["vs_9"]  # the tool would carry it twice


def test_set_max_output_tokens_holds_the_apis_floor(capsys):
    repl = _repl()
    commands.handle(repl, "/set max_output_tokens 15")
    assert repl.settings.max_output_tokens is None
    assert "at least 16, the API's own floor" in capsys.readouterr().out


def test_range_messages_say_the_range():
    from minx.settings import bounded_float

    with pytest.raises(ValueError, match="from 0 to 2"):
        bounded_float(3.0, 0.0, 2.0, "temperature")
    with pytest.raises(ValueError, match="of at least 0"):
        bounded_float(-1.0, 0.0, None, "stall_notice")


# -- memory -------------------------------------------------------------------


def test_memory_subcommands_route(monkeypatch, capsys, drain):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    repl = _repl()
    commands.handle(repl, "/memory add likes tea")
    assert "saving to the archive" in capsys.readouterr().out  # the prompt is back before the write lands
    drain()
    assert fake.saved == [("likes tea", False, None)]
    commands.handle(repl, "/memory core name is Q")
    drain()
    assert fake.saved[-1] == ("name is Q", True, None)
    commands.handle(repl, "/memory reload")
    assert repl.settings.memory_digest == "- reloaded fact"
    commands.handle(repl, "/memory search tea")
    commands.handle(repl, "/memory list")
    out = capsys.readouterr().out
    assert "hit tea" in out and "one" in out and "digest reloaded (digest changed" in out
    commands.handle(repl, "/memory reload")
    assert "digest reloaded; unchanged" in capsys.readouterr().out  # the same bytes cost no cache


def test_a_digest_that_fails_to_reload_says_so_and_the_last_one_stands(monkeypatch, capsys):
    class _Unreadable(_FakeBackend):
        def digest(self):
            raise RuntimeError("store unreadable")

    monkeypatch.setattr(memory, "_backend", _Unreadable())
    repl = _repl()
    repl.settings.memory_digest = "- standing fact"
    commands.handle(repl, "/memory reload")
    out = capsys.readouterr().out
    assert "! digest not reloaded (RuntimeError: store unreadable); the last one stands" in out
    assert "digest reloaded" not in out  # a failed read is never reported as a reload
    assert repl.settings.memory_digest == "- standing fact"


def test_memory_failures_read_as_failures(monkeypatch, capsys, drain):
    class _Failing(_FakeBackend):
        def save(self, text, core, replaces=None):
            raise RuntimeError("embedding endpoint down")

    monkeypatch.setattr(memory, "_backend", _Failing())
    repl = _repl()
    repl.settings.memory_digest = "- reloaded fact"  # what the backend's digest reads, so the failed save changes nothing
    memory.set_digest_listener(lambda text: setattr(repl.settings, "memory_digest", text))
    try:
        commands.handle(repl, "/memory core name is Q")
        drain()
        out = capsys.readouterr().out
        assert "! memory save failed: RuntimeError: embedding endpoint down" in out
        assert "digest changed" not in out  # nothing changed, so nothing is claimed
    finally:
        memory.set_digest_listener(None)


def test_a_core_save_says_the_digest_changed_only_when_it_did(monkeypatch, capsys, drain):
    memory._last_digest = None  # the digest before any save, so the first one changes it
    monkeypatch.setattr(memory, "_backend", _FakeBackend())
    repl = _repl()
    memory.set_digest_listener(lambda text: setattr(repl.settings, "memory_digest", text))
    try:
        commands.handle(repl, "/memory core name is Q")
        drain()
        assert "(digest changed" in capsys.readouterr().out
        commands.handle(repl, "/memory core name is Q")
        drain()
        assert "digest changed" not in capsys.readouterr().out  # the same digest again
    finally:
        memory.set_digest_listener(None)


def test_remember_routes_to_add(monkeypatch, capsys, drain):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    commands.handle(_repl(), "/remember drinks mate")
    drain()
    assert fake.saved == [("drinks mate", False, None)]
    commands.handle(_repl(), "/remember")
    assert "usage: /remember <text>" in capsys.readouterr().out
    assert len(fake.saved) == 1


def test_memory_forget_reaches_the_backend_and_bare_memory_shows_status(monkeypatch, capsys):
    fake = _FakeBackend()
    monkeypatch.setattr(memory, "_backend", fake)
    repl = _repl()
    commands.handle(repl, "/memory forget id:abc")
    assert fake.forgotten == ["id:abc"] and fake.saved == []
    assert "deleted 1 memory" in capsys.readouterr().out
    commands.handle(repl, "/memory")
    out = capsys.readouterr().out
    assert "digest: empty" in out and "usage: /memory list" in out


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


class _NamingClient:
    """Scripts the /save naming call: records the request, answers a stem."""

    def __init__(self, stem="Rust Borrow Checker!", raw=None, error=None):
        self.sent: dict = {}
        holder = self
        answer = json.dumps({"stem": stem}) if raw is None else raw

        class _Responses:
            @staticmethod
            def create(**kwargs):
                holder.sent = kwargs
                if error is not None:
                    raise error
                return SimpleNamespace(output_text=answer, usage=None)

        self.responses = _Responses


def _saving_repl(tmp_path, client=None):
    repl = _repl()
    repl.settings.out_dir = tmp_path / "out"
    repl.client = client or _NamingClient()
    repl.transcript = [("you", "q1"), ("minx", "first"), ("you", "q2"), ("minx", "the last reply")]
    return repl


def test_save_bare_writes_only_the_last_reply_under_a_model_chosen_name(tmp_path, capsys):
    repl = _saving_repl(tmp_path)
    commands.handle(repl, "/save")
    target = tmp_path / "out" / "rust-borrow-checker.md"
    assert target.read_text() == "the last reply\n"  # not the transcript, not "first"
    assert str(target) in capsys.readouterr().out
    sent = repl.client.sent
    assert sent["input"] == "the last reply" and sent["store"] is False
    assert sent["model"] == repl.settings.model
    assert sent["text"]["format"]["type"] == "json_schema" and sent["text"]["format"]["strict"]
    assert repl.usage.calls == 1  # the naming call counts toward the session


def test_save_numbers_a_name_already_taken(tmp_path):
    repl = _saving_repl(tmp_path)
    commands.handle(repl, "/save")
    commands.handle(repl, "/save")
    commands.handle(repl, "/save")
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert names == ["rust-borrow-checker-2.md", "rust-borrow-checker-3.md", "rust-borrow-checker.md"]


def test_save_named_writes_where_told_and_never_asks_the_model(tmp_path):
    repl = _saving_repl(tmp_path)
    commands.handle(repl, "/save notes.md")  # relative: under the output folder
    assert (tmp_path / "out" / "notes.md").read_text() == "the last reply\n"
    elsewhere = tmp_path / "elsewhere" / "keep.md"
    commands.handle(repl, f"/save {elsewhere}")  # absolute: taken as given
    assert elsewhere.read_text() == "the last reply\n"
    assert repl.client.sent == {}  # no naming call for a named save


def test_save_named_never_overwrites_and_says_where_it_went(tmp_path, capsys):
    repl = _saving_repl(tmp_path)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "notes.md").write_text("the user's own notes\n")
    commands.handle(repl, "/save notes.md")
    assert (tmp_path / "out" / "notes.md").read_text() == "the user's own notes\n"
    assert (tmp_path / "out" / "notes-2.md").read_text() == "the last reply\n"
    assert "(notes.md was taken)" in capsys.readouterr().out


def test_a_model_stem_is_only_as_long_as_the_filesystem_takes(tmp_path):
    from minx.core import content

    repl = _saving_repl(tmp_path, _NamingClient(stem="word " * 400))
    commands.handle(repl, "/save")
    [saved] = (tmp_path / "out").iterdir()
    assert len(saved.name.encode()) <= content.name_max(tmp_path)
    commands.handle(repl, "/save")  # the same long name again takes a numbered sibling that still fits
    again = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert len(again) == 2 and all(len(name.encode()) <= content.name_max(tmp_path) for name in again)


def test_save_with_no_reply_yet_warns(tmp_path, capsys):
    repl = _saving_repl(tmp_path)
    repl.transcript = [("you", "hi")]
    commands.handle(repl, "/save")
    assert "no reply to save" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_save_falls_back_to_a_timestamp_when_naming_fails(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(commands.content, "stamp", lambda: "20261107-120000")
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    for client in (
        _NamingClient(error=APIError("boom", request, body=None)),
        _NamingClient(raw="not json at all"),
    ):
        repl = _saving_repl(tmp_path, client)
        commands.handle(repl, "/save")
        assert "could not name the reply" in capsys.readouterr().out
    saved = sorted((tmp_path / "out").glob("reply-*.md"))
    assert [p.name for p in saved] == ["reply-20261107-120000-2.md", "reply-20261107-120000.md"]
    assert all(p.read_text() == "the last reply\n" for p in saved)


def test_save_all_writes_the_whole_transcript_stamped_and_private(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(commands.content, "stamp", lambda: "20261107-120000")
    repl = _saving_repl(tmp_path)
    commands.handle(repl, "/save all")
    saved = list((tmp_path / "out").glob("transcript-*.md"))
    assert [p.name for p in saved] == ["transcript-20261107-120000.md"]
    body = saved[0].read_text()
    assert body == "## you\n\nq1\n\n## minx\n\nfirst\n\n## you\n\nq2\n\n## minx\n\nthe last reply\n\n"
    mode = saved[0].stat().st_mode & 0o777
    assert mode & stat.S_IRUSR and not mode & (stat.S_IRWXG | stat.S_IRWXO)  # owner only
    assert repl.client.sent == {}  # the transcript is never sent for naming
    assert str(saved[0]) in capsys.readouterr().out
    commands.handle(repl, "/save all")  # a second save under the same stamp
    assert sorted(p.name for p in (tmp_path / "out").glob("transcript-*.md")) == [
        "transcript-20261107-120000-2.md", "transcript-20261107-120000.md",
    ]


def test_save_all_with_no_transcript_warns(tmp_path, capsys):
    repl = _saving_repl(tmp_path)
    repl.transcript = []
    commands.handle(repl, "/save all")
    assert "no transcript to save" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_save_keeps_a_reply_that_already_ends_in_a_newline(tmp_path):
    repl = _saving_repl(tmp_path)
    repl.transcript = [("minx", "done\n")]
    commands.handle(repl, "/save exact.md")
    assert (tmp_path / "out" / "exact.md").read_text() == "done\n"


def test_json_toggle_and_id(capsys):
    repl = _repl()
    commands.handle(repl, "/json on")
    assert repl.settings.log_json is True
    commands.handle(repl, "/id")
    assert repl.settings.cache_key in capsys.readouterr().out


# -- the read-only reporters ---------------------------------------------------


def test_help_lists_every_registered_command_and_no_other(capsys):
    commands.handle(_repl(), "/help")
    listed = {
        token.rstrip(",").removeprefix("/")
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("/")
        for token in line.split("  ")[0].split()
        if token.startswith("/")
    }
    assert listed == set(commands._COMMANDS)  # a substring match would let /tool stand in for /tools


def test_tools_marks_each_group_and_notes_what_it_still_needs(capsys):
    commands.handle(_repl(), "/tools")
    lines = capsys.readouterr().out.splitlines()
    marked = {line.split()[1]: line.split()[0] for line in lines if line.strip()[:3] in ("on ", "off")}
    assert marked["shell"] == "on" and marked["code_interpreter"] == "off"
    body = "\n".join(lines)
    assert "needs /files add" in body and "needs /mcp add" in body
    assert "create_tool" in body


def test_system_shows_then_replaces_the_instructions(capsys):
    repl = _repl()
    commands.handle(repl, "/system")
    assert "minx" in capsys.readouterr().out  # the default instructions
    commands.handle(repl, "/system be terse")
    assert repl.settings.instructions == "be terse"
    assert "instructions replaced" in capsys.readouterr().out


def test_usage_prints_the_session_totals(capsys):
    repl = _repl()
    repl.usage.add(None, "gpt-5.1", web_calls=2, images=1)
    commands.handle(repl, "/usage")
    out = capsys.readouterr().out
    assert "1 API calls" in out and "web 2" in out and "(partial)" in out
    assert "memory's own calls" in out and "not counted" in out  # mem0 bills through its own clients


# -- files and attachments -----------------------------------------------------


def test_files_lists_bare_and_routes_add(monkeypatch, capsys):
    repl = _repl()
    commands.handle(repl, "/files")
    assert "(none)" in capsys.readouterr().out
    added = []
    monkeypatch.setattr(
        commands.stores, "add_file", lambda client, settings, path: added.append(path)
    )
    commands.handle(repl, "/files add docs/manual.pdf")
    assert added == ["docs/manual.pdf"]
    repl.settings.vector_store_ids.append("vs_1")
    commands.handle(repl, "/files")
    assert "vs_1" in capsys.readouterr().out


def test_files_rejects_malformed_usage(capsys):
    repl = _repl()
    commands.handle(repl, "/files add")
    assert "usage:" in capsys.readouterr().out
    assert repl.settings.vector_store_ids == []


def test_files_add_takes_a_path_that_holds_a_space(monkeypatch):
    repl = _repl()
    added = []
    monkeypatch.setattr(
        commands.stores, "add_file", lambda client, settings, path: added.append(path)
    )
    commands.handle(repl, "/files add docs/my manual.pdf")
    assert added == ["docs/my manual.pdf"]  # the whole remainder, not its first word


def test_files_store_takes_exactly_one_id(monkeypatch, capsys):
    repl = _repl()
    before = set(repl.settings.enabled_tools)
    added = []
    monkeypatch.setattr(
        commands.stores, "add_file", lambda client, settings, path: added.append(path)
    )
    commands.handle(repl, "/files store a b")
    assert "usage: /files add <path> | /files store <id>" in capsys.readouterr().out
    assert repl.settings.vector_store_ids == [] and added == []
    assert repl.settings.enabled_tools == before  # nothing was attached


def test_attach_queues_a_real_file_for_the_next_message(tmp_path, capsys):
    repl = _repl()
    png = tmp_path / "shot.png"
    png.write_bytes(b"\x89PNG body")
    commands.handle(repl, f"/attach {png}")
    assert len(repl.attachments) == 1
    assert repl.attachments[0]["type"] == "input_image"
    assert "attached for next message" in capsys.readouterr().out
    commands.handle(repl, "/attach")
    assert "usage: /attach" in capsys.readouterr().out


# -- jobs ----------------------------------------------------------------------


def test_jobs_bare_lists_or_explains_how_to_make_one(monkeypatch, capsys):
    repl = _repl()
    monkeypatch.setattr(commands.jobs, "listing", list)
    commands.handle(repl, "/jobs")
    assert "no background jobs" in capsys.readouterr().out
    job = SimpleNamespace(id=4, commands=["sleep 60"])
    monkeypatch.setattr(commands.jobs, "listing", lambda: [job])
    monkeypatch.setattr(commands.jobs, "describe", lambda j: "running, 3s")
    commands.handle(repl, "/jobs")
    out = capsys.readouterr().out
    assert "4" in out and "running, 3s" in out and "sleep 60" in out


def test_jobs_by_id_shows_the_log_and_warns_on_a_bad_id(monkeypatch, capsys):
    repl = _repl()
    job = SimpleNamespace(id=4, commands=["sleep 60"])
    monkeypatch.setattr(commands.jobs, "get", lambda job_id: job if job_id == 4 else None)
    monkeypatch.setattr(commands.jobs, "describe", lambda j: "exit 0, 3s")
    monkeypatch.setattr(commands.jobs, "read_log", lambda j: "OUTPUT_MARKER\n")
    commands.handle(repl, "/jobs 4")
    assert "OUTPUT_MARKER" in capsys.readouterr().out
    monkeypatch.setattr(commands.jobs, "read_log", lambda j: "")
    commands.handle(repl, "/jobs 4")
    assert "(no output yet)" in capsys.readouterr().out
    for bad in ("/jobs 99", "/jobs later", "/jobs stop 99"):
        commands.handle(repl, bad)
        assert "no job" in capsys.readouterr().out
    commands.handle(repl, "/jobs 4 5")
    assert "usage: /jobs [id | stop <id>]" in capsys.readouterr().out


def test_jobs_stop_ends_a_running_job_and_says_when_it_had_finished(monkeypatch, capsys):
    repl = _repl()
    job = SimpleNamespace(id=4, commands=["sleep 60"])
    monkeypatch.setattr(commands.jobs, "get", lambda job_id: job if job_id == 4 else None)
    answers = iter([True, False])
    monkeypatch.setattr(commands.jobs, "stop", lambda j: next(answers))
    commands.handle(repl, "/jobs stop 4")
    assert "job 4 sent SIGTERM" in capsys.readouterr().out
    commands.handle(repl, "/jobs stop 4")
    assert "job 4 has already finished" in capsys.readouterr().out


# -- token counting and compaction ---------------------------------------------


class _DumpItem:
    def __init__(self, payload):
        self._payload = payload

    def model_dump(self, **kwargs):
        return dict(self._payload)


class _CountingClient:
    """Records what /tokens forwards to responses.input_tokens.count."""

    def __init__(self, input_tokens=1234):
        self.sent: dict = {}
        holder = self

        class _Counter:
            @staticmethod
            def count(**kwargs):
                holder.sent = kwargs
                return SimpleNamespace(input_tokens=input_tokens)

        self.responses = SimpleNamespace(input_tokens=_Counter)


def test_tokens_forwards_only_what_the_endpoint_accepts(capsys):
    repl = _repl()
    repl.client = _CountingClient()
    commands.handle(repl, "/tokens")
    sent = repl.client.sent
    for refused in ("store", "stream", "prompt_cache_key", "prompt_cache_retention", "include"):
        assert refused not in sent
    # the endpoint demands input, a chain id, or a prompt; stateless has no chain
    assert sent["input"] == " "
    assert sent["model"] == repl.settings.model
    assert "1,234" in capsys.readouterr().out


def test_tokens_counts_the_real_history_when_there_is_one():
    repl = _repl()
    repl.state.history = [{"role": "user", "content": "earlier"}]
    repl.client = _CountingClient()
    commands.handle(repl, "/tokens")
    assert repl.client.sent["input"] == [{"role": "user", "content": "earlier"}]


def test_compact_swaps_a_non_empty_history(capsys):
    repl = _repl()
    repl.state.history = [{"role": "user", "content": f"m{i}"} for i in range(4)]
    repl.last_context_tokens = 300_000
    compact_calls = []

    class _Responses:
        @staticmethod
        def compact(**kwargs):
            compact_calls.append(kwargs)
            return SimpleNamespace(
                output=[_DumpItem({"role": "user", "content": "summary"})],
                usage=SimpleNamespace(
                    input_tokens=90,
                    output_tokens=9,
                    total_tokens=99,
                    input_tokens_details=SimpleNamespace(cached_tokens=0),
                    output_tokens_details=SimpleNamespace(reasoning_tokens=0),
                ),
            )

    repl.client = SimpleNamespace(responses=_Responses)
    commands.handle(repl, "/compact")
    assert compact_calls[0]["input"] == [{"role": "user", "content": f"m{i}"} for i in range(4)]
    assert compact_calls[0]["instructions"] == engine.instructions(repl.settings)
    assert repl.state.history == [{"role": "user", "content": "summary"}]
    assert repl.last_context_tokens == 0
    assert "compacted 4 -> 1 items (99 tokens used)" in capsys.readouterr().out
