"""Prompt-cache byte stability, whose regression is a silent ~10x cost: an identical prefix across turns, tools in TOOL_KEYS order."""

import json
from types import SimpleNamespace

from minx.core import engine, toolkit
from minx.core.conversation import StatelessState
from minx.settings import MIN_OUTPUT_TOKENS, TOOL_KEYS, McpServer, Settings


def _full_settings() -> Settings:
    """Every tool group on except code_interpreter (shell's API rival)."""
    s = Settings()
    for key in TOOL_KEYS:
        if key != "code_interpreter":
            s.enable_tool(key)
    s.vector_store_ids.append("vs_1")
    s.mcp_servers.append(McpServer(label="lab", url="https://mcp.example", authorization="tok"))
    s.memory_digest = "- name is Q"
    return s


def _group(tool: dict) -> str:
    """Maps one emitted tool dict back to its TOOL_KEYS group (or gate)."""
    if tool["type"] == "function":
        name = tool["name"]
        if name in ("search_memory", "save_memory"):
            return "memory"
        if name == "create_tool":
            return "usertools"
        if name == "fetch_news":
            return "news"
        if name == "check_job":
            return "shell"
        return "functions"
    if tool["type"] == "custom":
        return "python"
    return tool["type"]


def test_every_request_key_but_the_input_is_identical_across_turns():
    s = _full_settings()
    s.max_output_tokens, s.parallel_tool_calls, s.service_tier = MIN_OUTPUT_TOKENS, False, "flex"
    s.show_reasoning, s.reasoning_context = True, "all_turns"
    state = StatelessState()
    pending = [{"role": "user", "content": "hi"}]
    r1 = engine.build_request(s, state.build_input(pending))
    state.commit(pending, SimpleNamespace(output=[]))
    r2 = engine.build_request(s, state.build_input([{"role": "user", "content": "more"}]))
    r1.pop("input")
    r2.pop("input")
    assert json.dumps(r1) == json.dumps(r2)


def test_a_clients_launch_keeps_the_prefix_identical_across_turns():
    s = _full_settings()
    s.client_tools = [{
        "type": "function", "name": "perform", "description": "Act.", "strict": True, "terminal": True,
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    }]
    s.memory_instructions, s.disabled_functions = " Keep names.", {"calc"}
    state = StatelessState()
    pending = [{"role": "user", "content": "hi"}]
    r1 = engine.build_request(s, state.build_input(pending))
    state.commit(pending, SimpleNamespace(output=[]))
    r2 = engine.build_request(s, state.build_input([{"role": "user", "content": "more"}]))
    r1.pop("input")
    r2.pop("input")
    assert json.dumps(r1) == json.dumps(r2)
    assert engine.instructions(s) == engine.instructions(s)


def test_build_tools_is_deterministic():
    s = _full_settings()
    assert json.dumps(toolkit.build_tools(s)) == json.dumps(toolkit.build_tools(s))


def test_tools_follow_tool_keys_order():
    s = _full_settings()
    groups = [_group(t) for t in toolkit.build_tools(s)]
    assert groups == (
        ["functions"] * 4        # the four builtin function tools
        + ["memory"] * 2         # always on, after functions
        + ["usertools"]          # create_tool (no user tools registered)
        + ["python", "news", "web_search", "image_generation",
           "shell", "shell",     # the shell tool, then check_job for what it backgrounds
           "apply_patch", "file_search", "mcp",
           "programmatic_tool_calling"]  # the hosted runtime is emitted last
    )


def test_rivals_never_coexist_in_tools():
    s = _full_settings()
    displaced = s.enable_tool("code_interpreter")
    assert displaced == "shell"
    groups = [_group(t) for t in toolkit.build_tools(s)]
    assert "code_interpreter" in groups and "shell" not in groups
    assert s.enable_tool("shell") == "code_interpreter"  # and back


def test_allowed_callers_ride_only_the_tools_the_api_accepts_them_on():
    s = _full_settings()  # programmatic_tool_calling is on
    callable_groups = {"functions", "memory", "usertools", "python", "news", "shell", "apply_patch", "mcp"}
    unmarked_groups = {"web_search", "image_generation", "file_search", "programmatic_tool_calling"}
    tools = toolkit.build_tools(s)
    assert {_group(t) for t in tools} == callable_groups | unmarked_groups
    for tool in tools:  # every tool, so a group's second member (the shell tool beside check_job) is seen too
        label = tool.get("name", tool["type"])
        if _group(tool) in callable_groups:
            assert tool["allowed_callers"] == ["direct", "programmatic"], label
        else:
            assert "allowed_callers" not in tool, label


def test_code_interpreter_carries_allowed_callers_when_it_is_the_live_rival():
    # _full_settings() leaves it off as shell's rival, so flipping the rivalry is the only way to see its field
    s = _full_settings()
    assert s.enable_tool("code_interpreter") == "shell"
    ci = next(t for t in toolkit.build_tools(s) if t["type"] == "code_interpreter")
    assert ci["allowed_callers"] == ["direct", "programmatic"]
    s.enabled_tools.discard("programmatic_tool_calling")
    ci = next(t for t in toolkit.build_tools(s) if t["type"] == "code_interpreter")
    assert "allowed_callers" not in ci


def test_allowed_callers_absent_without_the_runtime_and_constants_untouched():
    s = _full_settings()
    s.enabled_tools.discard("programmatic_tool_calling")
    tools = toolkit.build_tools(s)
    assert all("allowed_callers" not in t for t in tools)
    assert all(t["type"] != "programmatic_tool_calling" for t in tools)
    # the definitions are module constants; the caller list rides copies only
    from minx.tools import builtin_tools

    assert all("allowed_callers" not in d for d in builtin_tools.FUNCTION_DEFINITIONS)
    assert "allowed_callers" not in builtin_tools.PYTHON_TOOL_DEFINITION
