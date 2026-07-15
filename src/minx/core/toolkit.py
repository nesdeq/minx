"""Assembly of the tools[] and include[] request arrays.

Order is fixed and every dict is built deterministically: prompt caching needs
a byte-identical prefix across turns, and tool definitions are part of it.
"""

from __future__ import annotations

from minx import memory
from minx.tools import builtin_tools
from minx.tools import news
from minx.tools import usertools
from minx.settings import Settings


def build_tools(settings: Settings) -> list[dict]:
    tools: list[dict] = []
    on = settings.enabled_tools

    if "functions" in on:
        tools.extend(builtin_tools.FUNCTION_DEFINITIONS)
    tools.extend(memory.TOOL_DEFINITIONS)  # memory is not a tool group; it is always on
    if settings.usertools:
        tools.append(usertools.CREATE_TOOL_DEFINITION)
        tools.extend(usertools.definitions())
    if "python" in on:
        tools.append(builtin_tools.PYTHON_TOOL_DEFINITION)
    if "news" in on:
        tools.append(news.TOOL)

    if "web_search" in on:
        ws: dict = {"type": "web_search"}
        if settings.web_context_size:
            ws["search_context_size"] = settings.web_context_size
        filters: dict = {}
        if settings.web_allowed_domains:
            filters["allowed_domains"] = list(settings.web_allowed_domains)
        if settings.web_blocked_domains:
            filters["blocked_domains"] = list(settings.web_blocked_domains)
        if filters:
            ws["filters"] = filters
        tools.append(ws)

    if "image_generation" in on:
        img: dict = {
            "type": "image_generation",
            "size": settings.image.size,
            "quality": settings.image.quality,
            "output_format": settings.image.output_format,
            "background": settings.image.background,
        }
        if settings.image.model:
            img["model"] = settings.image.model
        if settings.image.input_fidelity:
            img["input_fidelity"] = settings.image.input_fidelity
        if settings.image.partial_images:
            img["partial_images"] = settings.image.partial_images
        tools.append(img)

    if "shell" in on:
        tools.append({"type": "shell", "environment": {"type": "local"}})

    if "apply_patch" in on:
        tools.append({"type": "apply_patch"})

    if "code_interpreter" in on:
        container: dict = {"type": "auto"}
        if settings.ci_memory_limit:
            container["memory_limit"] = settings.ci_memory_limit
        tools.append({"type": "code_interpreter", "container": container})

    if "file_search" in on and settings.vector_store_ids:
        tools.append(
            {"type": "file_search", "vector_store_ids": list(settings.vector_store_ids)}
        )

    if "mcp" in on:
        for server in settings.mcp_servers:
            mcp: dict = {
                "type": "mcp",
                "server_label": server.label,
                "server_url": server.url,
                "require_approval": server.require_approval,
            }
            if server.authorization:
                mcp["authorization"] = server.authorization
            tools.append(mcp)

    return tools


def build_include(settings: Settings) -> list[str]:
    include: list[str] = []
    on = settings.enabled_tools
    if "web_search" in on:
        include.append("web_search_call.action.sources")
    if "file_search" in on and settings.vector_store_ids:
        include.append("file_search_call.results")
    if "code_interpreter" in on:
        include.append("code_interpreter_call.outputs")
    # stateless store=false threading: reasoning items must round-trip encrypted
    include.append("reasoning.encrypted_content")
    return include
