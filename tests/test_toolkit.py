"""tools[] and include[] assembly, every branch: a missing or malformed entry surfaces only as a mid-session API rejection."""

from minx.core import toolkit
from minx.settings import McpServer, Settings
from minx.tools import usertools


def _types(settings):
    return [t["type"] for t in toolkit.build_tools(settings)]


def test_default_settings_tool_set():
    tools = toolkit.build_tools(Settings())
    types = [t["type"] for t in tools]
    assert types.count("function") == 9  # 4 builtins + 2 memory + create_tool + fetch_news + check_job
    assert "custom" in types            # run_python
    assert "web_search" in types and "image_generation" in types
    assert "shell" in types and "apply_patch" in types
    assert "file_search" not in types   # needs vector store ids
    assert "mcp" not in types           # needs servers
    assert "code_interpreter" not in types
    create = [t for t in tools if t.get("name") == "create_tool"]
    assert len(create) == 1             # usertools default on


def test_memory_tools_are_always_present():
    names = [t.get("name") for t in toolkit.build_tools(Settings())]
    assert "search_memory" in names and "save_memory" in names


def test_usertools_off_drops_create_tool():
    s = Settings()
    s.usertools = False
    assert "create_tool" not in [t.get("name") for t in toolkit.build_tools(s)]


def test_registered_user_tools_follow_create_tool_and_take_the_runtimes_callers(tmp_path):
    definition = {
        "type": "function", "name": "word_count", "description": "Count words.", "strict": True,
        "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    }
    (tmp_path / "word_count.py").write_text(
        usertools.render_tool_file(definition, "def run(args):\n    return ''\n", "created test")
    )
    usertools.configure(tmp_path)
    s = Settings()
    names = [t.get("name") for t in toolkit.build_tools(s)]
    assert names[names.index("create_tool") + 1] == "word_count"
    s.enable_tool("programmatic_tool_calling")
    tool = next(t for t in toolkit.build_tools(s) if t.get("name") == "word_count")
    assert tool["allowed_callers"] == ["direct", "programmatic"]
    s.usertools = False
    assert "word_count" not in [t.get("name") for t in toolkit.build_tools(s)]


def test_a_withheld_function_leaves_the_rest_of_its_group():
    s = Settings()
    s.disabled_functions = {"read_file", "list_dir", "calc"}
    names = [t.get("name") for t in toolkit.build_tools(s)]
    assert "get_local_time" in names and "fetch_news" in names and "web_search" in _types(s)
    assert not {"read_file", "list_dir", "calc"} & set(names)


_PERFORM = {
    "type": "function", "name": "perform", "description": "Act.", "strict": True,
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
}


def test_client_tools_follow_the_user_tools_without_their_flags():
    s = Settings()
    s.client_tools = [{**_PERFORM, "terminal": True}, {**_PERFORM, "name": "look", "ephemeral": True}]
    tools = toolkit.build_tools(s)
    names = [t.get("name") for t in tools]
    assert names[names.index("create_tool") + 1:names.index("create_tool") + 3] == ["perform", "look"]
    assert tools[names.index("perform")] == _PERFORM
    s.enable_tool("programmatic_tool_calling")
    perform = next(t for t in toolkit.build_tools(s) if t.get("name") == "perform")
    assert perform["allowed_callers"] == ["direct", "programmatic"]  # a program may call the client too
    assert "allowed_callers" not in s.client_tools[0]


def test_every_call_item_is_placed_in_its_family(tmp_path):
    from types import SimpleNamespace

    definition = {**_PERFORM, "name": "word_count"}
    (tmp_path / "word_count.py").write_text(usertools.render_tool_file(definition, "def run(args):\n    return ''\n", "created test"))
    usertools.configure(tmp_path)
    s = Settings()
    s.client_tools = [_PERFORM]
    cases = [
        (SimpleNamespace(type="function_call", name="get_local_time"), ("get_local_time", "builtin")),
        (SimpleNamespace(type="function_call", name="fetch_news"), ("fetch_news", "builtin")),
        (SimpleNamespace(type="function_call", name="create_tool"), ("create_tool", "builtin")),
        (SimpleNamespace(type="function_call", name="search_memory"), ("search_memory", "memory")),
        (SimpleNamespace(type="function_call", name="save_memory"), ("save_memory", "memory")),
        (SimpleNamespace(type="function_call", name="perform"), ("perform", "client")),
        (SimpleNamespace(type="function_call", name="word_count"), ("word_count", "user")),
        (SimpleNamespace(type="custom_tool_call", name="run_python"), ("run_python", "builtin")),
        (SimpleNamespace(type="shell_call"), ("shell", "builtin")),
        (SimpleNamespace(type="apply_patch_call"), ("apply_patch", "builtin")),
        (SimpleNamespace(type="web_search_call"), ("web_search", "hosted")),
        (SimpleNamespace(type="file_search_call"), ("file_search", "hosted")),
        (SimpleNamespace(type="image_generation_call"), ("image_generation", "hosted")),
        (SimpleNamespace(type="code_interpreter_call"), ("code_interpreter", "hosted")),
        (SimpleNamespace(type="mcp_call", name="lookup"), ("lookup", "hosted")),
        (SimpleNamespace(type="program"), ("programmatic_tool_calling", "hosted")),
        (SimpleNamespace(type="message"), None),
        (SimpleNamespace(type="reasoning"), None),
        (SimpleNamespace(type="mcp_list_tools"), None),
        (SimpleNamespace(type="mcp_approval_request"), None),
    ]
    for item, family in cases:
        assert toolkit.call_kind(item, s) == family, item.type


def test_a_group_turned_off_sends_nothing_of_itself():
    s = Settings()
    s.mcp_servers.append(McpServer(label="saved", url="https://a"))  # a saved server with its group off stays home
    for group in ("python", "web_search", "image_generation", "apply_patch"):
        s.enabled_tools.discard(group)
    types = _types(s)
    for kind in ("custom", "web_search", "image_generation", "apply_patch", "mcp"):
        assert kind not in types, kind


def test_check_job_rides_the_shell_group_not_functions():
    # a backgrounded shell call tells the model to call check_job, whether or not the function tools are on
    s = Settings()
    s.enabled_tools.discard("functions")
    names = [t.get("name") for t in toolkit.build_tools(s)]
    assert "check_job" in names and "read_file" not in names
    s.enabled_tools.discard("shell")
    assert "check_job" not in [t.get("name") for t in toolkit.build_tools(s)]


def test_shell_shape_is_local_environment():
    shell = next(t for t in toolkit.build_tools(Settings()) if t["type"] == "shell")
    assert shell == {"type": "shell", "environment": {"type": "local"}}


def test_web_search_filters_and_context():
    s = Settings()
    s.web_context_size = "high"
    s.web_allowed_domains = ["a.com"]
    s.web_blocked_domains = ["b.com"]
    ws = next(t for t in toolkit.build_tools(s) if t["type"] == "web_search")
    assert ws["search_context_size"] == "high"
    assert ws["filters"] == {"allowed_domains": ["a.com"], "blocked_domains": ["b.com"]}


def test_web_search_omits_empty_filters():
    ws = next(t for t in toolkit.build_tools(Settings()) if t["type"] == "web_search")
    assert "filters" not in ws and "search_context_size" not in ws


def test_image_generation_full_option_set():
    s = Settings()
    s.image.model = "gpt-image-2"
    s.image.size = "1024x1536"
    s.image.quality = "high"
    s.image.output_format = "webp"
    s.image.background = "transparent"
    s.image.input_fidelity = "high"
    img = next(t for t in toolkit.build_tools(s) if t["type"] == "image_generation")
    assert img["model"] == "gpt-image-2" and img["size"] == "1024x1536"
    assert img["quality"] == "high" and img["output_format"] == "webp"
    assert img["background"] == "transparent"
    assert img["input_fidelity"] == "high"


def test_image_generation_defaults_omit_optionals():
    img = next(t for t in toolkit.build_tools(Settings()) if t["type"] == "image_generation")
    assert "model" not in img and "input_fidelity" not in img


def test_mcp_server_with_and_without_auth():
    s = Settings()
    s.enable_tool("mcp")
    s.mcp_servers = [
        McpServer(label="open", url="https://a"),
        McpServer(label="locked", url="https://b", authorization="tok", require_approval="never"),
    ]
    servers = [t for t in toolkit.build_tools(s) if t["type"] == "mcp"]
    assert "authorization" not in servers[0]
    assert servers[0]["require_approval"] == "always"
    assert servers[1]["authorization"] == "tok"
    assert servers[1]["require_approval"] == "never"


def test_code_interpreter_memory_limit():
    s = Settings()
    s.enable_tool("code_interpreter")
    ci = next(t for t in toolkit.build_tools(s) if t["type"] == "code_interpreter")
    assert ci["container"] == {"type": "auto"}
    s.ci_memory_limit = "4g"
    ci = next(t for t in toolkit.build_tools(s) if t["type"] == "code_interpreter")
    assert ci["container"] == {"type": "auto", "memory_limit": "4g"}


def test_file_search_needs_store_ids():
    s = Settings()
    s.enable_tool("file_search")
    assert "file_search" not in _types(s)  # enabled but storeless: omitted
    s.vector_store_ids.append("vs_1")
    fs = next(t for t in toolkit.build_tools(s) if t["type"] == "file_search")
    assert fs["vector_store_ids"] == ["vs_1"]


def test_build_include_tracks_tools_and_always_ships_reasoning():
    s = Settings()  # web_search on
    include = toolkit.build_include(toolkit.build_tools(s))
    assert include == ["web_search_call.action.sources", "reasoning.encrypted_content"]
    s.enable_tool("file_search")
    s.vector_store_ids.append("vs_1")
    s.enable_tool("code_interpreter")
    include = toolkit.build_include(toolkit.build_tools(s))
    assert "file_search_call.results" in include
    assert "code_interpreter_call.outputs" in include
    assert include[-1] == "reasoning.encrypted_content"  # stateless passback, always


def test_build_include_asks_only_for_what_an_emitted_tool_produces():
    s = Settings()
    s.enabled_tools.discard("web_search")
    s.enable_tool("file_search")  # on, but with no store it is not emitted, so its results cannot come back
    assert toolkit.build_include(toolkit.build_tools(s)) == ["reasoning.encrypted_content"]
