"""tools[] and include[] assembly: every branch, since a silently missing or
malformed entry only surfaces as an API rejection mid-session."""

from minx.core import toolkit
from minx.settings import McpServer, Settings


def _types(settings):
    return [t["type"] for t in toolkit.build_tools(settings)]


def test_default_settings_tool_set():
    tools = toolkit.build_tools(Settings())
    types = [t["type"] for t in tools]
    assert types.count("function") == 9  # 5 builtins + 2 memory + create_tool + fetch_news
    assert "custom" in types            # run_python
    assert "web_search" in types and "image_generation" in types
    assert "shell" in types and "apply_patch" in types
    assert "file_search" not in types   # needs vector store ids
    assert "mcp" not in types           # needs servers
    assert "code_interpreter" not in types
    create = [t for t in tools if t.get("name") == "create_tool"]
    assert len(create) == 1             # usertools default on


def test_memory_off_drops_memory_tools():
    s = Settings()
    s.memory = "off"
    names = [t.get("name") for t in toolkit.build_tools(s)]
    assert "search_memory" not in names and "save_memory" not in names


def test_usertools_off_drops_create_tool():
    s = Settings()
    s.usertools = False
    assert "create_tool" not in [t.get("name") for t in toolkit.build_tools(s)]


def test_shell_shape_is_local_environment():
    shell = [t for t in toolkit.build_tools(Settings()) if t["type"] == "shell"][0]
    assert shell == {"type": "shell", "environment": {"type": "local"}}


def test_web_search_filters_and_context():
    s = Settings()
    s.web_context_size = "high"
    s.web_allowed_domains = ["a.com"]
    s.web_blocked_domains = ["b.com"]
    ws = [t for t in toolkit.build_tools(s) if t["type"] == "web_search"][0]
    assert ws["search_context_size"] == "high"
    assert ws["filters"] == {"allowed_domains": ["a.com"], "blocked_domains": ["b.com"]}


def test_web_search_omits_empty_filters():
    ws = [t for t in toolkit.build_tools(Settings()) if t["type"] == "web_search"][0]
    assert "filters" not in ws and "search_context_size" not in ws


def test_image_generation_full_option_set():
    s = Settings()
    s.image.model = "gpt-image-2"
    s.image.size = "1024x1536"
    s.image.quality = "high"
    s.image.output_format = "webp"
    s.image.background = "transparent"
    s.image.input_fidelity = "high"
    s.image.partial_images = 2
    img = [t for t in toolkit.build_tools(s) if t["type"] == "image_generation"][0]
    assert img["model"] == "gpt-image-2" and img["size"] == "1024x1536"
    assert img["quality"] == "high" and img["output_format"] == "webp"
    assert img["background"] == "transparent"
    assert img["input_fidelity"] == "high" and img["partial_images"] == 2


def test_image_generation_defaults_omit_optionals():
    img = [t for t in toolkit.build_tools(Settings()) if t["type"] == "image_generation"][0]
    assert "model" not in img and "input_fidelity" not in img and "partial_images" not in img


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
    ci = [t for t in toolkit.build_tools(s) if t["type"] == "code_interpreter"][0]
    assert ci["container"] == {"type": "auto"}
    s.ci_memory_limit = "4g"
    ci = [t for t in toolkit.build_tools(s) if t["type"] == "code_interpreter"][0]
    assert ci["container"] == {"type": "auto", "memory_limit": "4g"}


def test_file_search_needs_store_ids():
    s = Settings()
    s.enable_tool("file_search")
    assert "file_search" not in _types(s)  # enabled but storeless: omitted
    s.vector_store_ids.append("vs_1")
    fs = [t for t in toolkit.build_tools(s) if t["type"] == "file_search"][0]
    assert fs["vector_store_ids"] == ["vs_1"]


def test_build_include_tracks_tools_and_state():
    s = Settings()  # web_search on, stateless
    include = toolkit.build_include(s)
    assert include == ["web_search_call.action.sources", "reasoning.encrypted_content"]
    s.enable_tool("file_search")
    s.vector_store_ids.append("vs_1")
    s.enable_tool("code_interpreter")
    include = toolkit.build_include(s)
    assert "file_search_call.results" in include
    assert "code_interpreter_call.outputs" in include
    s.state_mode = "chain"
    assert "reasoning.encrypted_content" not in toolkit.build_include(s)
