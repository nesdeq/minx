"""build_request: what each setting puts on the wire under the API's names, the instructions it carries, and the tool guidance."""

from minx.core import engine
from minx.settings import _REASONING_MODULES, MIN_OUTPUT_TOKENS, Settings


def test_news_guidance_rides_the_tool_not_the_prompt():
    req = engine.build_request(Settings(), [])
    assert "fetch_news" not in req["instructions"]  # engine does not special-case it
    tool = next(t for t in req["tools"] if t.get("name") == "fetch_news")
    assert "call fetch_news immediately" in tool["description"]
    assert "grouped by theme" in tool["description"]


def test_instructions_name_the_output_folder_as_the_working_directory():
    # the model must know where its files land; the path is fixed for the session, so it rides the cached prefix
    settings = Settings()
    text = engine.build_request(settings, [])["instructions"]
    assert f"Your working directory is {settings.out_dir}" in text


def test_the_working_directory_is_named_only_while_a_tool_runs_in_it():
    # a client with no local tools would pay for a paragraph about a folder nothing of its own touches
    s = Settings()
    s.usertools = False
    for group in ("python", "shell", "apply_patch"):
        s.enabled_tools.discard(group)
    assert "working directory" not in engine.instructions(s)
    for group in ("python", "shell", "apply_patch"):
        s.enabled_tools.add(group)
        assert f"Your working directory is {s.out_dir}" in engine.instructions(s), group
        s.enabled_tools.discard(group)
    s.usertools = True
    assert f"Your working directory is {s.out_dir}" in engine.instructions(s)


def test_the_memory_policy_can_be_replaced_or_dropped():
    from minx import memory

    s = Settings()
    s.usertools = False
    assert engine.instructions(s).startswith(s.instructions + memory.INSTRUCTIONS)
    s.memory_instructions = " Remember names only."
    assert engine.instructions(s).startswith(s.instructions + " Remember names only. Your working directory")
    s.memory_instructions = ""
    text = engine.instructions(s)
    assert text.startswith(s.instructions + " Your working directory") and "persistent memory" not in text


def test_instructions_from_a_file_that_is_not_utf8_still_encode():
    # argv hands over a byte UTF-8 cannot read as a lone surrogate, which would fail every request
    s = Settings()
    s.instructions = "Caf\udce9 only."
    assert engine.instructions(s).startswith("Caf? only.")


def test_default_instructions_carry_every_reasoning_module_numbered():
    text = engine.build_request(Settings(), [])["instructions"]
    assert len(_REASONING_MODULES) == 39
    for n, module in enumerate(_REASONING_MODULES, 1):
        assert f"\n{n}. {module}\n" in text, n
    assert "SELF-DISCOVER" in text


def test_sampling_rides_only_an_explicit_effort_none():
    # an omitted effort is the model default, a reasoning effort on gpt-6, which rejects temperature (verified live)
    s = Settings()
    s.temperature, s.top_p = 0.5, 0.9
    for effort, sent in ((None, False), ("xhigh", False), ("none", True)):
        s.effort = effort
        req = engine.build_request(s, [])
        assert ("temperature" in req, "top_p" in req) == (sent, sent), effort


def test_every_request_is_stateless_streamed_and_cache_keyed():
    # dropping store or the cache key passes every other test: one keeps the thread at OpenAI, the other is a silent ~10x cost
    s = Settings()
    req = engine.build_request(s, [])
    assert req["store"] is False and req["stream"] is True
    assert req["prompt_cache_key"] == s.cache_key
    assert req["prompt_cache_retention"] == s.cache_retention
    assert req["text"] == {"verbosity": s.verbosity}
    s.verbosity = None
    assert "text" not in engine.build_request(s, [])


def test_each_request_setting_reaches_the_wire_under_its_api_name_and_only_when_set():
    unset = engine.build_request(Settings(), [])
    for key in ("max_output_tokens", "parallel_tool_calls", "service_tier"):
        assert key not in unset, key
    assert unset["reasoning"] == {"effort": "xhigh"}  # summaries hidden, so none is asked for
    s = Settings()
    s.max_output_tokens = MIN_OUTPUT_TOKENS
    s.service_tier = "flex"
    s.show_reasoning, s.summary, s.reasoning_context = True, "detailed", "all_turns"
    for parallel in (False, True):  # sent whenever set, false as much as true
        s.parallel_tool_calls = parallel
        req = engine.build_request(s, [])
        assert req["parallel_tool_calls"] is parallel
    assert req["max_output_tokens"] == MIN_OUTPUT_TOKENS
    assert req["service_tier"] == "flex"
    assert req["reasoning"] == {"effort": "xhigh", "summary": "detailed", "context": "all_turns"}


def test_a_summary_rides_only_an_effort_that_reasons_and_no_effort_sends_no_reasoning():
    s = Settings()
    s.show_reasoning, s.reasoning_context = True, "all_turns"
    s.effort = "none"
    assert engine.build_request(s, [])["reasoning"] == {"effort": "none", "context": "all_turns"}
    s.effort = None  # the model's own default
    assert "reasoning" not in engine.build_request(s, [])
