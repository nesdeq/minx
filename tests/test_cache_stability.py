"""Prompt-cache byte-stability: within a session the request prefix
(instructions, tools[], include[]) must be byte-identical across turns, and
the tools array must follow the fixed TOOL_KEYS order. A regression here is a
silent ~10x input-cost increase, never an exception."""

import json
from types import SimpleNamespace

from minx.core import engine, toolkit
from minx.core.conversation import StatelessState
from minx.settings import TOOL_KEYS, McpServer, Settings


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
        return "functions"
    if tool["type"] == "custom":
        return "python"
    return tool["type"]


def test_request_prefix_bytes_stable_across_turns():
    s = _full_settings()
    state = StatelessState()
    pending = [{"role": "user", "content": "hi"}]
    r1 = engine.build_request(s, state, state.build_input(pending))
    state.commit(pending, SimpleNamespace(id="r1", output=[]))
    r2 = engine.build_request(s, state, state.build_input([{"role": "user", "content": "more"}]))
    for key in ("model", "instructions", "include", "tools"):
        assert json.dumps(r1[key], sort_keys=False) == json.dumps(r2[key], sort_keys=False)


def test_build_tools_is_deterministic():
    s = _full_settings()
    assert json.dumps(toolkit.build_tools(s)) == json.dumps(toolkit.build_tools(s))
    assert json.dumps(toolkit.build_include(s)) == json.dumps(toolkit.build_include(s))


def test_tools_follow_tool_keys_order():
    s = _full_settings()
    groups = [_group(t) for t in toolkit.build_tools(s)]
    assert groups == (
        ["functions"] * 5        # the five builtin function tools
        + ["memory"] * 2         # gated on settings.memory, sits after functions
        + ["usertools"]          # create_tool (no user tools registered)
        + ["python", "news", "web_search", "image_generation",
           "shell", "apply_patch", "file_search", "mcp",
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
    by_group = {_group(t): t for t in toolkit.build_tools(s)}
    for group in ("functions", "memory", "usertools", "python", "news",
                  "shell", "apply_patch", "mcp"):
        assert by_group[group]["allowed_callers"] == ["direct", "programmatic"], group
    for group in ("web_search", "image_generation", "file_search",
                  "programmatic_tool_calling"):
        assert "allowed_callers" not in by_group[group], group


def test_code_interpreter_carries_allowed_callers_when_it_is_the_live_rival():
    # _full_settings() omits it as shell's API rival, so it falls into neither
    # list above; flipping the rivalry is the only way to see the field at all.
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


def test_include_always_carries_encrypted_reasoning():
    assert "reasoning.encrypted_content" in toolkit.build_include(_full_settings())
