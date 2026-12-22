"""Tools the bridge's client declares at launch and answers itself: their checks, their flags, and the outputs it hands back."""

from __future__ import annotations

import base64
import binascii
import json

from minx import ui
from minx.core import content
from minx.settings import Settings
from minx.tools import builtin_tools, usertools

# the flags a declaration may carry beside the API's own fields; neither is sent
FLAGS = ("terminal", "ephemeral")

# the content items a list output may hold and the fields each takes (Responses create reference, function_call_output.output)
_ITEM_FIELDS = {
    "input_text": {"type", "text"},
    "input_image": {"type", "image_url", "detail"},
}
_IMAGE_DETAILS = ("low", "high", "auto", "original")
_IMAGE_MEDIA_TYPES = tuple(dict.fromkeys(content.IMAGE_TYPES.values()))


def parse(text: str) -> list[dict]:
    """--client-tools: a JSON array of strict function tools, each with its optional flags; ValueError says what is wrong."""
    try:
        declared = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"--client-tools is not valid JSON: {exc}") from None
    if not isinstance(declared, list):
        raise ValueError("--client-tools expects a JSON array of function tools")
    builtins = usertools.builtin_names()
    names: set[str] = set()
    for index, tool in enumerate(declared):
        problem = _declaration_problem(tool, builtins, names)
        if problem is not None:
            raise ValueError(f"--client-tools[{index}]: {problem}")
        names.add(tool["name"])
    return declared


def _declaration_problem(tool: object, builtins: set[str], names: set[str]) -> str | None:
    """Why one declared tool is not a strict function tool the API takes under a name of its own, or None."""
    if not isinstance(tool, dict):
        return "a tool must be a JSON object"
    name = tool.get("name")
    if (
        not isinstance(name, str)
        or not usertools.API_FUNCTION_NAME.fullmatch(name)
        or len(name) > usertools.API_FUNCTION_NAME_MAX
    ):
        return f"name must match [a-zA-Z0-9_-]+ and be at most {usertools.API_FUNCTION_NAME_MAX} characters"
    if name in builtins:
        return f"{name!r} collides with a built-in tool"
    if name in names:
        return f"{name!r} is declared twice"
    for flag in FLAGS:
        if flag in tool and not isinstance(tool[flag], bool):
            return f"{name!r}: {flag} must be true or false"
    problem = usertools.strict_problem(_sent(tool))
    return None if problem is None else f"{name!r}: {problem}"


def _sent(tool: dict) -> dict:
    """A declaration as the API gets it, its flags left out."""
    return {key: value for key, value in tool.items() if key not in FLAGS}


def definitions(settings: Settings) -> list[dict]:
    """The client's tools as the API gets them, in the order declared."""
    return [_sent(tool) for tool in settings.client_tools]


def names(settings: Settings) -> frozenset[str]:
    return frozenset(tool["name"] for tool in settings.client_tools)


def find(settings: Settings, name: str) -> dict | None:
    """The client's declaration of the tool by that name, or None."""
    return next((tool for tool in settings.client_tools if tool["name"] == name), None)


def flagged(settings: Settings, name: str, flag: str) -> bool:
    tool = find(settings, name)
    return tool is not None and tool.get(flag) is True


def ends_turn(work: list, settings: Settings) -> bool:
    """Whether a response's calls are all terminal client tools, whose outputs end a turn that has said something without another request."""
    return all(item.type == "function_call" and flagged(settings, item.name, "terminal") for item in work)


def ask(name: str, arguments: dict) -> object:
    """The client's output for one call; the bridge binds its protocol here, and only --bridge takes client tools."""
    raise RuntimeError(f"no bridge client is bound to answer {name}")


def dispatch(name: str, arguments: str) -> str | list[dict]:
    """Hands one call to the client and returns its output, or an error string the model reacts to when the API would refuse it."""
    args = builtin_tools.parse_arguments(arguments)
    if isinstance(args, str):
        return args
    output = ask(name, args)
    try:
        return _checked(output)
    except ValueError as exc:
        ui.warn(f"{name}: the client's output was refused: {exc}")
        return f"error: the client answered with an output the API does not take: {exc}"


def _checked(output: object) -> str | list[dict]:
    """The client's output as function_call_output takes it; ValueError says why it would not, before it can reach the history."""
    if isinstance(output, str):
        return output
    if not isinstance(output, list) or not output:
        raise ValueError("expected a string or a non-empty list of input_text and input_image items")
    for item in output:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind not in _ITEM_FIELDS:
            raise ValueError("each item must be an object of type input_text or input_image")
        extra = set(item) - _ITEM_FIELDS[kind]
        if extra:
            raise ValueError(f"{kind} takes no {', '.join(sorted(extra))}")
        if kind == "input_text" and not isinstance(item.get("text"), str):
            raise ValueError("input_text needs its text as a string")
        if kind == "input_image":
            _check_image(item)
    return output


def _check_image(item: dict) -> None:
    """An input_image whose image_url is a base64 data URL of an image type the API takes, as content.encode_attachment writes one."""
    head, sep, data = str(item.get("image_url")).partition(";base64,")
    if not sep or head.removeprefix("data:") not in _IMAGE_MEDIA_TYPES or not head.startswith("data:"):
        raise ValueError(f"input_image needs image_url as a base64 data URL of {', '.join(_IMAGE_MEDIA_TYPES)}")
    try:
        image = base64.b64decode(data, validate=True)
    except binascii.Error as exc:
        raise ValueError(f"input_image's data URL holds invalid base64: {exc}") from None
    if not image:
        raise ValueError("input_image's data URL holds no image")
    if "detail" in item and item["detail"] not in _IMAGE_DETAILS:
        raise ValueError(f"detail must be one of {', '.join(_IMAGE_DETAILS)}")
