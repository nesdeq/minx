"""Prompt-cache byte-stability: within a session the request prefix
(instructions, tools[], include[]) must be byte-identical across turns, and
the tools array must follow the fixed TOOL_KEYS order. A regression here is a
silent ~10x input-cost increase, never an exception."""

import json
from types import SimpleNamespace

from minx.core import engine, toolkit
from minx.core.conversation import StatelessState
from minx.settings import McpServer, Settings, TOOL_KEYS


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
           "shell", "apply_patch", "file_search", "mcp"]
    )


def test_rivals_never_coexist_in_tools():
    s = _full_settings()
    displaced = s.enable_tool("code_interpreter")
    assert displaced == "shell"
    groups = [_group(t) for t in toolkit.build_tools(s)]
    assert "code_interpreter" in groups and "shell" not in groups
    assert s.enable_tool("shell") == "code_interpreter"  # and back


def test_stateless_include_carries_encrypted_reasoning():
    s = _full_settings()
    assert "reasoning.encrypted_content" in toolkit.build_include(s)
    s.state_mode = "chain"
    assert "reasoning.encrypted_content" not in toolkit.build_include(s)
