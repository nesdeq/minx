"""Model-authored tools: one file each, loaded by ast and never executed there, run in a fresh subprocess per call."""

from __future__ import annotations

import ast
import copy
import datetime as dt
import json
import pprint
import re
from pathlib import Path

from minx import ui
from minx.core import content
from minx.tools import builtin_tools

CREATE_TOOL_DEFINITION: dict = {
    "type": "function",
    "name": "create_tool",
    "description": (
        "Create or update a reusable local tool when a capability is missing. "
        "The user reviews the code and approves it, unless they chose to approve "
        "everything in advance; it then runs on their machine whenever you call "
        "the new tool, and persists across sessions. Resubmit under the same name "
        "only to fix or change the code; never resubmit unchanged code."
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
                    "fresh isolated subprocess under minx's interpreter, inside the "
                    "output folder, so the standard library and minx's installed "
                    "dependencies are importable (a module sitting in the output "
                    "folder is not) and relative paths land there; prefer the "
                    "standard library so the tool stays portable. The return value "
                    "is shown to you."
                ),
            },
        },
        "required": ["name", "description", "parameters_json", "python_code"],
        "additionalProperties": False,
    },
}

# appended to the instructions while user tools are on
INSTRUCTIONS = f" When a reusable capability is missing, build it with {CREATE_TOOL_DEFINITION['name']}."

# the API's own rule, verified live: ^[a-zA-Z0-9_-]+$ up to 128
API_FUNCTION_NAME = re.compile(r"[a-zA-Z0-9_-]+")
API_FUNCTION_NAME_MAX = 128
# a user tool's name inside that rule; its file <name>.py makes NAME_MAX the other bound
_NAME_CHARSET = re.compile(r"[a-z][a-z0-9_]*")

# Feeds the tool file path as argv and the call arguments as JSON on stdin.
_RUNNER = (
    "import importlib.util, json, sys\n"
    "spec = importlib.util.spec_from_file_location('minx_user_tool', sys.argv[1])\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "print(mod.run(json.loads(sys.stdin.read() or '{}')), end='')\n"
)

_dir: Path | None = None
_registry: dict[str, tuple[dict, Path]] = {}
_held: frozenset[str] = frozenset()  # the names the bridge's client declared tools under


def builtin_names() -> set[str]:
    """Every name minx's own tools take, which neither a user tool nor a client tool may."""
    return set(builtin_tools.function_names()) | {
        CREATE_TOOL_DEFINITION["name"],
        builtin_tools.PYTHON_TOOL_DEFINITION["name"],
    }


def _name_limit() -> int:
    """Longest name that both the API and the tools directory will accept."""
    name_max = content.name_max(_dir or Path.cwd())
    return API_FUNCTION_NAME_MAX if name_max is None else min(API_FUNCTION_NAME_MAX, name_max - len(".py"))


def _name_problem(name: object) -> str | None:
    """Why a tool name is unusable, or None: the API's charset and length, the file name limit, the built-ins and client tools it may not shadow."""
    limit = _name_limit()
    if not isinstance(name, str) or not _NAME_CHARSET.fullmatch(name) or len(name) > limit:
        return f"name must match [a-z][a-z0-9_]* and be at most {limit} characters"
    if name in builtin_names():
        return f"{name!r} collides with a built-in tool"
    if name in _held:
        return f"{name!r} is a tool the bridge's client declared"
    return None


def _definition_problem(definition: dict, stem: str) -> str | None:
    """Why a loaded TOOL is not what create_tool would have written into its file, or None."""
    problem = _name_problem(definition.get("name"))
    if problem is not None:
        return problem
    if definition["name"] != stem:
        return f"name {definition['name']!r} does not match its file"
    return strict_problem(definition)


def strict_problem(definition: dict) -> str | None:
    """Why a definition is not a strict function tool in the form the API takes as sent, or None."""
    if definition.get("type") != "function" or definition.get("strict") is not True:
        return "not a strict function tool"
    if not isinstance(definition.get("description"), str):
        return "description must be a string"
    schema = definition.get("parameters")
    if not isinstance(schema, dict) or schema.get("type") != "object" or "anyOf" in schema:
        return "parameters must be a JSON Schema of type object, with no anyOf at its root"
    try:
        fixed = copy.deepcopy(schema)
        _strictify(fixed)
    except RecursionError:
        return "parameters are nested too deeply"
    except ValueError as exc:
        return f"invalid parameters: {exc}"
    if fixed != schema:
        return "parameters are not in strict form: every object closed, every property required"
    return _json_problem(definition)


def _json_problem(definition: dict) -> str | None:
    """Why a definition fails the JSON the SDK sends every request as, which would fail each one carrying it, or None."""
    try:
        json.dumps(definition, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except UnicodeEncodeError:
        return "the text holds a lone surrogate, which UTF-8 cannot encode"
    except ValueError:
        return "invalid parameters: numbers must be finite"
    except TypeError as exc:  # a hand-written file can hold what JSON has no form for, a set or bytes
        return str(exc)
    return None


def configure(directory: Path, held: frozenset[str] = frozenset()) -> None:
    """Loads every persisted tool that passes create_tool's own checks, held naming the client's tools; any other file is skipped with a warning."""
    global _dir, _held
    _dir = directory
    _held = held
    _dir.mkdir(parents=True, exist_ok=True)
    _registry.clear()
    for path in sorted(_dir.glob("*.py")):
        try:
            definition = _read_definition(path)
            problem = _definition_problem(definition, path.stem)
        except Exception as exc:
            ui.warn(f"skipping user tool {path.name}: {type(exc).__name__}: {exc}")
            continue
        if problem is not None:
            ui.warn(f"skipping user tool {path.name}: {problem}")
            continue
        _registry[definition["name"]] = (definition, path)


def _read_definition(path: Path) -> dict:
    """Extracts the TOOL literal via ast once the file compiles as it runs; the file is not executed."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    compile(tree, path.name, "exec", dont_inherit=True)  # as the import loader compiles it; a __future__ import after TOOL parses but does not compile
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "TOOL" for t in node.targets
        ):
            definition = ast.literal_eval(node.value)
            if not isinstance(definition, dict) or "name" not in definition:
                raise ValueError("TOOL must be a dict with a name")
            _require_run(tree)
            return definition
    raise ValueError("no TOOL definition found")


def _require_run(tree: ast.Module) -> None:
    """Raises ValueError unless a tool's source defines run where every call looks for it."""
    if not any(isinstance(node, ast.FunctionDef) and node.name == "run" for node in tree.body):
        raise ValueError("run(args) must be defined at module level")


def definitions() -> list[dict]:
    """Registered tool schemas in name order (stable bytes for the cache)."""
    return [definition for _, (definition, _) in sorted(_registry.items())]


def handles(name: str) -> bool:
    """True for the tools usertools dispatches: create_tool and any user tool."""
    return name == CREATE_TOOL_DEFINITION["name"] or name in _registry


def dispatch(name: str, arguments: str, auto: bool) -> str:
    """Runs create_tool, its gate answered unasked under auto, or a user tool; any failure returns as an error string, as a built-in call's does."""
    try:
        if name == CREATE_TOOL_DEFINITION["name"]:
            return handle_create(arguments, auto)
        return run(name, arguments)
    except Exception as exc:
        return f"error: {type(exc).__name__}: {exc}"


def count() -> int:
    return len(_registry)


def listing() -> list[str]:
    return [f"{name}  ({path.name})" for name, (_, path) in sorted(_registry.items())]


def remove(name: str) -> bool:
    """Deletes a user tool's file, registered or skipped at startup; False when there is none by that name."""
    if _dir is None or not _NAME_CHARSET.fullmatch(name):  # the charset keeps the name a plain file in the folder
        return False
    path = _dir / f"{name}.py"
    if name not in _registry and not path.is_file():
        return False
    path.unlink(missing_ok=True)  # first, so a failure leaves the registry matching the disk
    _registry.pop(name, None)
    return True


def _strictify(node) -> None:
    """Strict-mode fixup, closed objects and every property required, recursing by structure so a property named "properties" stays one."""
    if isinstance(node, list):
        for value in node:
            _strictify(value)
        return
    if not isinstance(node, dict):
        # every position here must hold a schema; a scalar cannot be closed
        raise ValueError("a schema must be a JSON object")
    for keyword in ("allOf", "not", "dependentRequired", "dependentSchemas", "if", "then", "else"):
        if keyword in node:
            raise ValueError(f"{keyword!r} is not a supported strict-mode keyword")
    declared = node.get("type")
    types = declared if isinstance(declared, list) else [declared]
    is_object = "object" in types
    if is_object and "properties" not in node:
        node["properties"] = {}
    if "properties" in node:
        # properties describes an object alone; another declared type contradicts it
        if declared is not None and not is_object:
            raise ValueError("'properties' is only valid on an object")
        properties = node["properties"]
        if not isinstance(properties, dict):
            # present but not a map: unclosable, and the API rejects it every call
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
    for key in ("$defs", "definitions"):
        if key in node:
            if not isinstance(node[key], dict):
                raise ValueError(f"{key!r} must be a JSON object")
            for value in node[key].values():
                _strictify(value)
    for key in ("anyOf", "oneOf"):
        if key in node:
            if not isinstance(node[key], list):
                raise ValueError(f"{key!r} must be a list of schemas")
            _strictify(node[key])


def handle_create(arguments: str, auto: bool = False) -> str:
    """Validate, gate on approval unless auto answers it, persist, register. Returns model feedback."""
    if _dir is None:
        return "error: user tools are disabled"
    args = builtin_tools.parse_arguments(arguments)
    if isinstance(args, str):
        return args
    fields = {key: args.get(key, "") for key in ("name", "description", "parameters_json", "python_code")}
    for key, value in fields.items():
        if not isinstance(value, str):
            return f"error: {key} must be a string"

    name = fields["name"]
    problem = _name_problem(name)
    if problem is not None:
        return f"error: {problem}"

    try:
        schema = json.loads(fields["parameters_json"])
    except json.JSONDecodeError as exc:
        return f"error: parameters_json is not valid JSON: {exc}"
    except RecursionError:
        return "error: parameters_json is nested too deeply to parse"
    try:
        _strictify(schema)
    except RecursionError:
        return "error: parameters_json is nested too deeply to process"
    except ValueError as exc:
        return f"error: invalid parameters_json: {exc}"
    definition = {
        "type": "function",
        "name": name,
        "description": fields["description"],
        "strict": True,
        "parameters": schema,
    }
    problem = strict_problem(definition)  # the loader's own check, so a tool registered now is one the next start takes
    if problem is not None:
        return f"error: {problem}"

    # the reviewed text is the text that runs: a lone CR hides code in the approval block but ends a line for Python
    code = builtin_tools.python_source(fields["python_code"])
    try:
        _require_run(ast.parse(code))
    except (SyntaxError, RecursionError) as exc:
        # RecursionError: nesting past the parser's stack
        return f"error: python_code does not parse: {type(exc).__name__}: {exc}"
    except ValueError as exc:
        return f"error: python_code: {exc}"

    path = _dir / f"{name}.py"
    # a file the startup checks skipped is replaced as surely as a registered tool's, and the gate says so
    action = "update" if name in _registry or path.exists() else "create"
    stamp = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    # render before prompting: pprint and json recurse, and a stack blowout must not land after approval
    try:
        body = render_tool_file(definition, code, f"{action}d {stamp}")
        preview = json.dumps(definition, indent=2)
    except RecursionError:
        return "error: parameters_json is nested too deeply to render"
    try:
        # the file that runs puts TOOL before the code, so a __future__ import in the code parses alone but does not compile; dont_inherit compiles as the import loader does
        compile(body, f"{name}.py", "exec", dont_inherit=True)
    except (SyntaxError, RecursionError) as exc:
        return f"error: python_code does not compile inside the tool file: {type(exc).__name__}: {exc}"
    ui.show_block(preview + "\n\n" + code, f"create_tool: {action} {name}")
    # --yes stops short of here: reviewing model-authored code is the security boundary, and only auto answers it
    if not ui.confirm(f"register tool {name!r}? it will run locally when called", auto):
        return "user declined to register this tool"

    content.write_atomic(path, body)  # whole or not at all: a write cut short must not leave a working tool truncated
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
        proc = builtin_tools.isolated(["-c", _RUNNER, str(path)], builtin_tools.workdir(), arguments or "{}")
    except (OSError, ValueError) as exc:
        return f"error: tool {name!r} could not be run: {type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return (
            f"error: tool {name!r} exited with {proc.returncode}\n"
            f"{proc.stderr.strip()}\n"
            "Fix the code and resubmit it with create_tool under the same name."
        )
    return proc.stdout
