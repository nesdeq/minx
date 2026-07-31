"""Assembly of the tools[] and include[] request arrays.

Order is fixed and every dict is built deterministically: prompt caching needs
a byte-identical prefix across turns, and tool definitions are part of it.
"""

from __future__ import annotations

from minx import memory
from minx.settings import Settings
from minx.tools import builtin_tools, news, usertools


def _program_callable(tool: dict, on: bool) -> dict:
    """A copy of a tool definition the hosted program may drive, alongside the
    model's own direct calls. Definitions are module constants, so the caller
    list is added to a copy and never written into the constant itself. Only the
    tool types the API accepts it on get it; the rest stay direct-only."""
    return {**tool, "allowed_callers": ["direct", "programmatic"]} if on else tool


def build_tools(settings: Settings) -> list[dict]:
    tools: list[dict] = []
    on = settings.enabled_tools
    ptc = "programmatic_tool_calling" in on

    if "functions" in on:
        tools.extend(_program_callable(t, ptc) for t in builtin_tools.FUNCTION_DEFINITIONS)
    # memory is not a tool group; it is always on
    tools.extend(_program_callable(t, ptc) for t in memory.TOOL_DEFINITIONS)
    if settings.usertools:
        tools.append(_program_callable(usertools.CREATE_TOOL_DEFINITION, ptc))
        tools.extend(_program_callable(t, ptc) for t in usertools.definitions())
    if "python" in on:
        tools.append(_program_callable(builtin_tools.PYTHON_TOOL_DEFINITION, ptc))
    if "news" in on:
        tools.append(_program_callable(news.TOOL, ptc))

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
        tools.append(img)

    if "shell" in on:
        tools.append(
            _program_callable({"type": "shell", "environment": {"type": "local"}}, ptc)
        )

    if "apply_patch" in on:
        tools.append(_program_callable({"type": "apply_patch"}, ptc))

    if "code_interpreter" in on:
        container: dict = {"type": "auto"}
        if settings.ci_memory_limit:
            container["memory_limit"] = settings.ci_memory_limit
        tools.append(
            _program_callable({"type": "code_interpreter", "container": container}, ptc)
        )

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
            tools.append(_program_callable(mcp, ptc))

    if ptc:
        # the hosted runtime itself, last so the groups above keep their order
        tools.append({"type": "programmatic_tool_calling"})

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
