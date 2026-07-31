"""Self-extending tools: the model authors new function tools at runtime.

A user tool is one Python file in the tools directory: a TOOL definition dict
(the schema sent to the API) plus run(args: dict) -> str. minx generates the
file from an approved create_tool call. Loading parses the file with ast and
never executes it; execution happens only at call time, in a fresh subprocess
for crash isolation. Creation prompts even under --yes, since reviewing the
source is the security boundary against prompt-injected tool creation; only
--auto, a standing answer to every gate, waives it.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import os
import pprint
import re
import subprocess
import sys
from pathlib import Path

from minx import ui
from minx.tools import builtin_tools

CREATE_TOOL_DEFINITION: dict = {
    "type": "function",
    "name": "create_tool",
    "description": (
        "Create or update a reusable local tool when a capability is missing. "
        "The user reviews and must approve the code; it then runs on their "
        "machine whenever you call the new tool, and persists across sessions. "
        "Resubmit under the same name only to fix or change the code; never "
        "resubmit unchanged code."
    ),
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Tool name: lowercase, digits, underscores; starts with a letter.",
            },
            "description": {
                "type": "string",
                "description": "One sentence: what the tool does and when to use it.",
            },
            "parameters_json": {
                "type": "string",
                "description": (
                    "JSON Schema (type object) for the tool's arguments, as a JSON "
                    "string. Strict-mode fixups are applied automatically."
                ),
            },
            "python_code": {
                "type": "string",
                "description": (
                    "Python source defining run(args: dict) -> str. Runs in a "
                    "fresh subprocess under minx's interpreter, so the standard "
                    "library and minx's installed dependencies are importable; "
                    "prefer the standard library so the tool stays portable. "
                    "The return value is shown to you."
                ),
            },
        },
        "required": ["name", "description", "parameters_json", "python_code"],
        "additionalProperties": False,
    },
}

# The API's own function-name rule, verified live: ^[a-zA-Z0-9_-]+$ up to 128
# characters. minx generates the file <name>.py, so the filesystem's NAME_MAX
# is the other real bound; whichever is smaller wins, and neither is invented.
_NAME_CHARSET = re.compile(r"[a-z][a-z0-9_]*")
API_FUNCTION_NAME_MAX = 128

# Feeds the tool file path as argv and the call arguments as JSON on stdin.
_RUNNER = (
    "import importlib.util, json, sys\n"
    "spec = importlib.util.spec_from_file_location('minx_user_tool', sys.argv[1])\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "print(mod.run(json.loads(sys.stdin.read() or '{}')), end='')\n"
)

_dir: Path | None = None
_auto: bool = False
_registry: dict[str, tuple[dict, Path]] = {}


def _reserved_names() -> set[str]:
    return set(builtin_tools._HANDLERS) | {
        CREATE_TOOL_DEFINITION["name"],
        builtin_tools.PYTHON_TOOL_DEFINITION["name"],
    }


def _name_limit() -> int:
    """Longest name that both the API and the tools directory will accept."""
    suffix = ".py"
    try:
        name_max = os.pathconf(_dir or Path.cwd(), "PC_NAME_MAX")
    except (OSError, ValueError, AttributeError):
        return API_FUNCTION_NAME_MAX
    return min(API_FUNCTION_NAME_MAX, int(name_max) - len(suffix))


def configure(directory: Path, auto: bool = False) -> None:
    """Loads every persisted tool; corrupt files are skipped with a warning."""
    global _dir, _auto
    _dir = directory
    _auto = auto
    _dir.mkdir(parents=True, exist_ok=True)
    _registry.clear()
    for path in sorted(_dir.glob("*.py")):
        try:
            definition = _read_definition(path)
            name = definition["name"]
            if name in _reserved_names():
                ui.warn(f"skipping user tool {path.name}: reserved name {name!r}")
                continue
            _registry[name] = (definition, path)
        except Exception as exc:
            ui.warn(f"skipping user tool {path.name}: {type(exc).__name__}: {exc}")


def _read_definition(path: Path) -> dict:
    """Extracts the TOOL literal via ast; the file is not executed."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "TOOL" for t in node.targets
        ):
            definition = ast.literal_eval(node.value)
            if not isinstance(definition, dict) or "name" not in definition:
                raise ValueError("TOOL must be a dict with a name")
            return definition
    raise ValueError("no TOOL definition found")


def definitions() -> list[dict]:
    """Registered tool schemas in name order (stable bytes for the cache)."""
    return [definition for _, (definition, _) in sorted(_registry.items())]


def exists(name: str) -> bool:
    return name in _registry


def handles(name: str) -> bool:
    """True for the tools usertools dispatches: create_tool and any user tool."""
    return name == CREATE_TOOL_DEFINITION["name"] or name in _registry


def dispatch(name: str, arguments: str) -> str:
    if name == CREATE_TOOL_DEFINITION["name"]:
        return handle_create(arguments)
    return run(name, arguments)


def count() -> int:
    return len(_registry)


def listing() -> list[str]:
    return [f"{name}  ({path.name})" for name, (_, path) in sorted(_registry.items())]


def remove(name: str) -> bool:
    if name not in _registry:
        return False
    _, path = _registry.pop(name)
    path.unlink(missing_ok=True)
    return True


def _strictify(node) -> None:
    """Recursive strict-mode fixup: closed objects, every property required.

    Recursion is structural (property values, items, $defs, unions), never a
    blind walk of dict values: a parameter literally named "properties" must
    not be mistaken for a schema keyword.
    """
    if isinstance(node, list):
        for value in node:
            _strictify(value)
        return
    if not isinstance(node, dict):
        # every position this recursion reaches must hold a schema; a scalar
        # parked in one is malformed and cannot be closed, so it is refused
        # rather than shipped untouched
        raise ValueError("a schema must be a JSON object")
    for keyword in ("not", "if", "then", "else"):
        if keyword in node:
            raise ValueError(f"{keyword!r} is not a supported strict-mode keyword")
    declared = node.get("type")
    types = declared if isinstance(declared, list) else [declared]
    is_object = "object" in types
    if is_object and "properties" not in node:
        node["properties"] = {}
    if "properties" in node:
        # properties describes an object and nothing else, so a node carrying it
        # under another declared type is a contradiction the fixup cannot resolve
        if declared is not None and not is_object:
            raise ValueError("'properties' is only valid on an object")
        properties = node["properties"]
        if not isinstance(properties, dict):
            # present but not a map (null, a list, a scalar): it cannot be closed,
            # and left alone it would ship a schema the API rejects on every call
            raise ValueError("'properties' must be a JSON object")
        if declared is None:
            node["type"] = "object"  # strict mode requires an explicit type on every node
        node["additionalProperties"] = False
        node["required"] = list(properties)
        for name, prop_schema in properties.items():
            if not isinstance(prop_schema, dict):
                raise ValueError(f"property {name!r} must be a JSON object")
            _strictify(prop_schema)
    if "items" in node:
        _strictify(node["items"])
    if "prefixItems" in node:
        if not isinstance(node["prefixItems"], list):
            raise ValueError("'prefixItems' must be a list of schemas")
        _strictify(node["prefixItems"])
    if "$defs" in node:
        defs = node["$defs"]
        if not isinstance(defs, dict):
            raise ValueError("'$defs' must be a JSON object")
        for value in defs.values():
            _strictify(value)
    for key in ("anyOf", "oneOf", "allOf"):
        if key in node:
            if not isinstance(node[key], list):
                raise ValueError(f"{key!r} must be a list of schemas")
            _strictify(node[key])


def handle_create(arguments: str) -> str:
    """Validate, gate on approval, persist, register. Returns model feedback."""
    if _dir is None:
        return "error: user tools are disabled"
    try:
        args = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        return f"error: arguments were not valid JSON: {exc}"
    except RecursionError:
        # json's decoder recurses per level of nesting, and how much headroom
        # it has varies by interpreter; the model must get feedback either way
        return "error: arguments are nested too deeply to parse"

    name = args.get("name", "")
    limit = _name_limit()
    if not _NAME_CHARSET.fullmatch(name) or len(name) > limit:
        return f"error: name must match [a-z][a-z0-9_]* and be at most {limit} characters"
    if name in _reserved_names():
        return f"error: {name!r} collides with a built-in tool"

    try:
        schema = json.loads(args.get("parameters_json", ""))
    except json.JSONDecodeError as exc:
        return f"error: parameters_json is not valid JSON: {exc}"
    except RecursionError:
        return "error: parameters_json is nested too deeply to parse"
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return "error: parameters_json must be a JSON Schema of type object"
    try:
        _strictify(schema)
    except RecursionError:
        return "error: parameters_json is nested too deeply to process"
    except ValueError as exc:
        return f"error: invalid parameters_json: {exc}"

    code = args.get("python_code", "")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"error: python_code has a syntax error: {exc}"
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        return "error: python_code must define run(args) at module level"

    definition = {
        "type": "function",
        "name": name,
        "description": args.get("description", ""),
        "strict": True,
        "parameters": schema,
    }
    action = "update" if name in _registry else "create"
    stamp = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    # Render before prompting: pprint and json both recurse, and a depth that
    # blows the stack must not do it after the user has already approved.
    try:
        body = render_tool_file(definition, code, f"{action}d {stamp}")
        preview = json.dumps(definition, indent=2)
    except RecursionError:
        return "error: parameters_json is nested too deeply to render"
    ui.show_block(preview + "\n\n" + code, f"create_tool: {action} {name}")
    # --yes stops short of here: reviewing model-authored code is the security
    # boundary. --auto is the one answer that covers it.
    if not ui.confirm(f"register tool {name!r}? it will run locally when called", _auto):
        return "user declined to register this tool"

    path = _dir / f"{name}.py"
    path.write_text(body, encoding="utf-8")
    _registry[name] = (definition, path)
    ui.status(f"tool {name} registered ({path})")
    return f"tool {name!r} is registered and callable from now on"


def render_tool_file(definition: dict, code: str, stamp: str) -> str:
    """Tool file body; TOOL must be a Python literal so ast can reload it."""
    stamp = " ".join(stamp.split())  # keep the stamp on its single comment line
    literal = pprint.pformat(definition, sort_dicts=False)
    return (
        f"# minx user tool ({stamp}); loaded via ast, executed in a subprocess.\n"
        f"TOOL = {literal}\n\n{code.rstrip()}\n"
    )


def run(name: str, arguments: str) -> str:
    """Executes a registered tool in a subprocess; errors return as strings."""
    if name not in _registry:
        return f"error: unknown user tool {name!r}"
    _, path = _registry[name]
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _RUNNER, str(path)],
            input=arguments or "{}",
            capture_output=True,
            text=True,
            check=False,  # the caller reports the exit code to the model
        )
    except (OSError, ValueError) as exc:
        return f"error: tool {name!r} could not be run: {type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return (
            f"error: tool {name!r} exited with {proc.returncode}\n"
            f"{proc.stderr.strip()}\n"
            "Fix the code and resubmit it with create_tool under the same name."
        )
    return proc.stdout
