"""Model-authored tools: the strict-schema fixup, create_tool's checks and gate, persistence round trips, load-time checks, and the isolated runner."""

import json
import subprocess
import sys

from minx.tools import usertools


def _definition() -> dict:
    return {
        "type": "function",
        "name": "word_count",
        "description": "Count words.",
        "strict": True,  # must round-trip as Python True; JSON true breaks ast reload
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": ["string", "null"]}},
            "required": ["text"],
            "additionalProperties": False,
        },
    }


CODE = "def run(args: dict) -> str:\n    return str(len((args.get('text') or '').split()))\n"


def test_render_roundtrip(tmp_path):
    path = tmp_path / "word_count.py"
    path.write_text(usertools.render_tool_file(_definition(), CODE, "created test"))
    assert usertools._read_definition(path) == _definition()


def test_configure_loads_rendered_tool(tmp_path):
    (tmp_path / "word_count.py").write_text(
        usertools.render_tool_file(_definition(), CODE, "created test")
    )
    usertools.configure(tmp_path)
    assert usertools.handles("word_count")
    assert usertools.definitions() == [_definition()]
    assert usertools.run("word_count", '{"text": "one two three"}') == "3"


def test_user_tool_runs_in_the_output_folder(tmp_path, monkeypatch):
    from minx.tools import builtin_tools

    writer = {**_definition(), "name": "writer"}
    code = "def run(args):\n    open('made.txt', 'w').write('x')\n    return 'ok'\n"
    (tmp_path / "writer.py").write_text(usertools.render_tool_file(writer, code, "created test"))
    monkeypatch.setattr(builtin_tools, "_workdir", tmp_path / "out")
    usertools.configure(tmp_path)
    assert usertools.run("writer", "{}") == "ok"
    assert (tmp_path / "out" / "made.txt").read_text() == "x"


def test_strictify_nested_objects():
    schema = {
        "type": "object",
        "properties": {
            "outer": {"type": "object", "properties": {"inner": {"type": "string"}}}
        },
    }
    usertools._strictify(schema)
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["outer"]
    inner = schema["properties"]["outer"]
    assert inner["additionalProperties"] is False
    assert inner["required"] == ["inner"]


def test_strictify_survives_property_named_properties():
    schema = {
        "type": "object",
        "properties": {"properties": {"type": "string"}, "other": {"type": "integer"}},
    }
    usertools._strictify(schema)
    assert schema["required"] == ["properties", "other"]
    assert schema["properties"]["properties"] == {"type": "string"}
    assert schema["properties"]["other"] == {"type": "integer"}


def test_strictify_object_without_properties():
    schema = {"type": "object"}
    usertools._strictify(schema)
    assert schema["additionalProperties"] is False
    assert schema["required"] == []


def test_strictify_nullable_object():
    schema = {
        "type": "object",
        "properties": {
            "config": {"type": ["object", "null"], "properties": {"depth": {"type": "integer"}}}
        },
    }
    usertools._strictify(schema)
    inner = schema["properties"]["config"]
    assert inner["additionalProperties"] is False
    assert inner["required"] == ["depth"]


def test_strictify_rejects_non_dict_properties():
    import pytest
    with pytest.raises(ValueError):
        usertools._strictify({"type": "object", "properties": 5})
    # nested, too: a malformed inner object must not slip through as unclosed
    with pytest.raises(ValueError):
        usertools._strictify(
            {"type": "object", "properties": {"x": {"type": "object", "properties": "oops"}}}
        )


def test_strictify_types_a_node_that_only_declares_properties():
    # strict mode requires a type on every node; closing one without it ships a schema the API always rejects
    schema = {"type": "object", "properties": {"inner": {"properties": {"x": {"type": "string"}}}}}
    usertools._strictify(schema)
    inner = schema["properties"]["inner"]
    assert inner["type"] == "object"
    assert inner["additionalProperties"] is False and inner["required"] == ["x"]


def test_strictify_recurses_into_prefix_items():
    schema = {
        "type": "object",
        "properties": {
            "tup": {"type": "array", "prefixItems": [{"type": "object", "properties": {"p": {"type": "string"}}}]}
        },
    }
    usertools._strictify(schema)
    first = schema["properties"]["tup"]["prefixItems"][0]
    assert first["additionalProperties"] is False and first["required"] == ["p"]


def test_strictify_rejects_a_non_dict_property_value():
    import pytest
    with pytest.raises(ValueError):
        usertools._strictify({"type": "object", "properties": {"x": 5}})


def test_strictify_rejects_keywords_the_api_refuses():
    import pytest
    for keyword in ("allOf", "not", "dependentRequired", "dependentSchemas", "if", "then", "else"):
        with pytest.raises(ValueError, match=f"'{keyword}' is not a supported"):
            usertools._strictify({"type": "object", "properties": {"a": {"type": "string", keyword: {}}}})


def test_strictify_closes_definitions_under_either_keyword():
    for keyword in ("$defs", "definitions"):
        schema = {"type": "object", keyword: {"step": {"type": "object", "properties": {"k": {"type": "string"}}}}}
        usertools._strictify(schema)
        assert schema[keyword]["step"]["additionalProperties"] is False, keyword
        assert schema[keyword]["step"]["required"] == ["k"], keyword


def test_strictify_rejects_properties_under_another_type():
    # properties on a non-object cannot be closed, so the fixup refuses it rather than leave a banned keyword unwalked
    import pytest
    with pytest.raises(ValueError):
        usertools._strictify({
            "type": "object",
            "properties": {
                "a": {"type": "array", "properties": {"b": {"type": "object", "not": {}}}}
            },
        })


def test_strictify_rejects_malformed_properties_without_a_type():
    import pytest
    with pytest.raises(ValueError):
        usertools._strictify({"type": "object", "properties": {"nested": {"properties": []}}})


def test_strictify_rejects_garbage_in_a_schema_slot():
    import pytest
    for bad in (
        {"type": "object", "properties": {"a": {"type": "array", "items": "nope"}}},
        {"type": "object", "properties": {"a": {"type": "array", "prefixItems": "nope"}}},
        {"type": "object", "properties": {"a": {"type": "array", "prefixItems": [3]}}},
        {"type": "object", "properties": {"a": {"anyOf": "nope"}}},
        {"type": "object", "properties": {"a": {"anyOf": [None]}}},
        {"type": "object", "$defs": "nope"},
        {"type": "object", "$defs": {"x": 5}},
    ):
        with pytest.raises(ValueError):
            usertools._strictify(bad)


def test_strictify_recurses_into_items():
    schema = {
        "type": "object",
        "properties": {
            "xs": {"type": "array", "items": {"type": "object", "properties": {"k": {"type": "string"}}}}
        },
    }
    usertools._strictify(schema)
    item = schema["properties"]["xs"]["items"]
    assert item["additionalProperties"] is False and item["required"] == ["k"]


def test_create_tool_refuses_a_schema_that_is_not_strict_legal(tmp_path):
    bad = json.dumps({
        "type": "object",
        "properties": {
            "a": {"type": "array", "properties": {"b": {"type": "object", "not": {}}}}
        },
    })
    usertools.configure(tmp_path)
    out = usertools.handle_create(json.dumps({
        "name": "poisoned", "description": "d",
        "parameters_json": bad, "python_code": CODE,
    }), auto=True)
    assert out.startswith("error:") and "only valid on an object" in out
    assert list(tmp_path.glob("*.py")) == []  # nothing reached disk
    assert not usertools.handles("poisoned")


def test_create_reports_unrenderable_depth_instead_of_crashing(tmp_path):
    # pprint gives out far sooner than _strictify's recursion guard, and unguarded that would crash after approval
    usertools.configure(tmp_path)
    deep = {"type": "object", "properties": {}}
    node = deep
    for _ in range(300):
        node["properties"]["n"] = {"type": "object", "properties": {}}
        node = node["properties"]["n"]
    out = usertools.handle_create(json.dumps({
        "name": "deeptool", "description": "d", "parameters_json": json.dumps(deep),
        "python_code": "def run(args):\n    return ''",
    }))
    assert out.startswith("error:") and "deeply" in out
    assert list(tmp_path.glob("*.py")) == []  # nothing half-written


def test_strictify_rejects_explicit_null_properties():
    # an explicit "properties": null is malformed, not absent, and gets the same error as any non-map
    import pytest
    with pytest.raises(ValueError):
        usertools._strictify({"type": "object", "properties": None})


def test_render_tool_file_stamp_stays_one_comment_line(tmp_path):
    # a stamp holding a newline must not break out of its comment into live source
    path = tmp_path / "word_count.py"
    path.write_text(
        usertools.render_tool_file(_definition(), CODE, "created\nimport os")
    )
    lines = path.read_text().splitlines()
    assert lines[0].startswith("# minx user tool") and lines[0].endswith("subprocess.")
    assert usertools._read_definition(path) == _definition()


def test_run_reports_a_spawn_failure(tmp_path, monkeypatch):
    (tmp_path / "word_count.py").write_text(
        usertools.render_tool_file(_definition(), CODE, "created test")
    )
    usertools.configure(tmp_path)

    def boom(*args, **kwargs):
        raise OSError("cannot spawn")

    monkeypatch.setattr(subprocess, "Popen", boom)
    out = usertools.run("word_count", "{}")
    assert out.startswith("error:") and "could not be run" in out


def test_a_tool_that_fails_tells_the_model_to_fix_it(tmp_path):
    _write_tool(tmp_path, "broken", {**_definition(), "name": "broken"},
                "def run(args):\n    raise ValueError('bad input')\n")
    usertools.configure(tmp_path)
    out = usertools.run("broken", "{}")
    assert out.startswith("error: tool 'broken' exited with 1\n")
    assert "ValueError: bad input" in out  # its stderr, so the model sees why
    assert out.endswith("Fix the code and resubmit it with create_tool under the same name.")
    assert usertools.run("ghost", "{}") == "error: unknown user tool 'ghost'"


def test_create_tool_gate_yields_only_to_auto(tmp_path, monkeypatch):
    import pytest

    from minx import ui

    payload = json.dumps({
        "name": "word_count", "description": "Count words.",
        "parameters_json": json.dumps(
            {"type": "object", "properties": {"text": {"type": ["string", "null"]}}}
        ),
        "python_code": CODE,
    })
    usertools.configure(tmp_path)
    monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
    assert "registered" in usertools.handle_create(payload, auto=True)
    assert (tmp_path / "word_count.py").exists()

    asked = []  # without auto the gate is back, and a decline holds
    monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append(auto_yes) or False)
    assert usertools.handle_create(payload) == "user declined to register this tool"
    assert asked == [False]  # the gate is asked with auto off, not answered for the user


def _write_tool(directory, stem, definition, code=CODE):
    (directory / f"{stem}.py").write_text(usertools.render_tool_file(definition, code, "created test"))


def test_loading_holds_a_tool_file_to_create_tools_own_checks(tmp_path, capsys):
    good = _definition()
    _write_tool(tmp_path, "word_count", good)
    _write_tool(tmp_path, "renamed", good)                               # name is not its file
    _write_tool(tmp_path, "check_job", {**good, "name": "check_job"})   # shadows a built-in
    _write_tool(tmp_path, "Bad_Name", {**good, "name": "Bad_Name"})     # outside the charset
    loose = {**good, "name": "loose", "parameters": {"type": "object", "properties": {"t": {"type": "string"}}}}
    _write_tool(tmp_path, "loose", loose)                               # never went through strict fixup
    not_strict = {**good, "name": "not_strict", "strict": False}
    _write_tool(tmp_path, "not_strict", not_strict)
    usertools.configure(tmp_path)
    assert usertools.definitions() == [good]
    out = capsys.readouterr().out
    for stem in ("renamed", "check_job", "Bad_Name", "loose", "not_strict"):
        assert f"skipping user tool {stem}.py" in out, stem


def test_loading_skips_a_file_whose_tool_literal_is_malformed(tmp_path, capsys):
    good = _definition()
    (tmp_path / "no_tool.py").write_text(CODE)
    (tmp_path / "not_a_dict.py").write_text("TOOL = 5\n\n" + CODE)
    _write_tool(tmp_path, "nodesc", {**good, "name": "nodesc", "description": 5})
    _write_tool(tmp_path, "noparams", {**good, "name": "noparams", "parameters": {"type": "string"}})
    _write_tool(tmp_path, "badprops", {**good, "name": "badprops", "parameters": {"type": "object", "properties": 5}})
    # written by hand: 1e999 reads back as inf, which the SDK cannot serialize, so every request carrying it would fail
    (tmp_path / "bounded.py").write_text(
        "TOOL = {'type': 'function', 'name': 'bounded', 'description': 'd', 'strict': True, "
        "'parameters': {'type': 'object', 'properties': {'n': {'type': 'number', 'maximum': 1e999}}, "
        "'required': ['n'], 'additionalProperties': False}}\n\n" + CODE
    )
    _write_tool(tmp_path, "norun", {**good, "name": "norun"}, "def main(args):\n    return ''\n")
    _write_tool(tmp_path, "half", {**good, "name": "half", "description": "half \ud83d"})
    usertools.configure(tmp_path)
    assert usertools.definitions() == []
    out = capsys.readouterr().out
    for stem, why in (
        ("norun", "run(args) must be defined at module level"),
        ("half", "the text holds a lone surrogate, which UTF-8 cannot encode"),
        ("no_tool", "no TOOL definition found"),
        ("not_a_dict", "TOOL must be a dict with a name"),
        ("nodesc", "description must be a string"),
        ("noparams", "parameters must be a JSON Schema of type object"),
        ("badprops", "invalid parameters: 'properties' must be a JSON object"),
        ("bounded", "invalid parameters: numbers must be finite"),
    ):
        assert f"skipping user tool {stem}.py: " in out and why in out, stem


def test_loading_skips_a_tool_file_that_does_not_compile(tmp_path, capsys):
    # TOOL comes first in the file, so a __future__ import in the code parses but is a SyntaxError when compiled
    _write_tool(tmp_path, "word_count", _definition(), "from __future__ import annotations\n\n" + CODE)
    usertools.configure(tmp_path)
    assert not usertools.handles("word_count")
    assert "skipping user tool word_count.py: SyntaxError" in capsys.readouterr().out


def test_create_tool_refuses_code_that_does_not_compile_inside_the_tool_file(tmp_path, monkeypatch):
    import ast

    import pytest

    from minx import ui

    code = "from __future__ import annotations\n\n" + CODE
    ast.parse(code)  # on its own the code is fine; only the rendered file, TOOL first, is not
    usertools.configure(tmp_path)
    # the refusal lands before the user is shown the code or asked to approve it
    monkeypatch.setattr(ui, "show_block", lambda *a: pytest.fail("code that cannot run must not be shown"))
    monkeypatch.setattr(ui, "confirm", lambda *a: pytest.fail("code that cannot run must not be asked about"))
    out = usertools.handle_create(json.dumps({
        "name": "word_count", "description": "d", "parameters_json": '{"type": "object"}', "python_code": code,
    }))
    assert out.startswith("error: python_code does not compile inside the tool file: SyntaxError")
    assert list(tmp_path.glob("*.py")) == []
    assert not usertools.handles("word_count")


# code whose verdict usertools' own __future__ annotations would change on Python before 3.14, and which 3.14 refuses either way
WALRUS_ANNOTATION_CODE = "def f(a: (b := 1)):\n    return a\n\n\ndef run(args):\n    return 'ran ok'\n"


def _loader_takes(path) -> bool:
    """Whether the import loader the runner uses compiles the file."""
    probe = "import importlib.util, sys\nimportlib.util.spec_from_file_location('m', sys.argv[1]).loader.get_code('m')"
    return subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(path)], capture_output=True, check=False).returncode == 0


def test_create_tool_gives_the_import_loaders_verdict(tmp_path):
    usertools.configure(tmp_path / "tools")
    probe = tmp_path / "probe.py"
    for code in (CODE, WALRUS_ANNOTATION_CODE):
        probe.write_text(usertools.render_tool_file(_definition(), code, "probe"))
        assert ("registered" in _create("word_count", python_code=code)) == _loader_takes(probe), code


def test_loading_gives_the_import_loaders_verdict(tmp_path):
    for code in (CODE, WALRUS_ANNOTATION_CODE):
        _write_tool(tmp_path, "word_count", _definition(), code)
        usertools.configure(tmp_path)
        assert usertools.handles("word_count") == _loader_takes(tmp_path / "word_count.py"), code


def _create(name="t", parameters_json='{"type": "object"}', python_code=CODE, description="d"):
    """create_tool with its gate answered, as under auto."""
    return usertools.handle_create(json.dumps({
        "name": name, "description": description, "parameters_json": parameters_json, "python_code": python_code,
    }), auto=True)


def test_create_tool_refuses_a_name_the_api_the_folder_or_a_built_in_holds(tmp_path, monkeypatch):
    # the name becomes the file <name>.py, so it is the only thing between the model and a path outside the folder
    usertools.configure(tmp_path)
    rule = "error: name must match [a-z][a-z0-9_]* and be at most {} characters"
    for name in ("Upper", "../x", "a" * (usertools.API_FUNCTION_NAME_MAX + 1)):
        assert _create(name) == rule.format(usertools.API_FUNCTION_NAME_MAX), name
    assert _create("read_file") == "error: 'read_file' collides with a built-in tool"
    monkeypatch.setattr(usertools.content, "name_max", lambda directory: 20)  # a filesystem tighter than the API
    assert _create("a" * 18) == rule.format(20 - len(".py"))
    assert list(tmp_path.glob("*.py")) == []


def test_a_name_the_bridges_client_holds_is_no_user_tools(tmp_path, capsys):
    # one name would ride tools[] twice, and its calls could reach only one of the two
    _write_tool(tmp_path, "perform", {**_definition(), "name": "perform"})
    _write_tool(tmp_path, "word_count", _definition())
    usertools.configure(tmp_path, frozenset({"perform"}))
    assert [definition["name"] for definition in usertools.definitions()] == ["word_count"]
    assert "skipping user tool perform.py: 'perform' is a tool the bridge's client declared" in capsys.readouterr().out
    assert _create("perform") == "error: 'perform' is a tool the bridge's client declared"
    assert usertools.builtin_names() >= {"create_tool", "run_python", "read_file", "search_memory", "check_job"}


def test_create_tool_refuses_a_schema_or_code_it_could_not_run(tmp_path):
    usertools.configure(tmp_path)
    assert _create(parameters_json="not json").startswith("error: parameters_json is not valid JSON")
    for root in ('{"type": "string"}', '[{"type": "object"}]', '{"type": "object", "anyOf": [{"type": "object"}]}'):
        assert _create(parameters_json=root) == "error: parameters must be a JSON Schema of type object, with no anyOf at its root", root
    assert _create(python_code="x = 1\n") == "error: python_code: run(args) must be defined at module level"
    half = "error: the text holds a lone surrogate, which UTF-8 cannot encode"
    assert _create(description="half \ud83d") == half
    assert _create(parameters_json='{"type": "object", "properties": {"a": {"type": "string", "description": "\\ud83d"}}}') == half
    assert usertools.handle_create("not json").startswith("error: arguments were not valid JSON")
    assert list(tmp_path.glob("*.py")) == [] and usertools.definitions() == []


def test_a_reloaded_tool_keeps_the_bytes_it_was_first_sent_in(tmp_path):
    # the request prefix is byte-compared across sessions, and dict equality would miss a reordered key
    usertools.configure(tmp_path)
    assert "registered" in _create("word_count", json.dumps(_definition()["parameters"]), description="Count words.")
    sent = json.dumps(usertools.definitions())
    usertools.configure(tmp_path)
    assert json.dumps(usertools.definitions()) == sent


def test_tools_registered_out_of_order_are_offered_by_name(tmp_path):
    usertools.configure(tmp_path)
    for name in ("zeta", "alpha"):
        assert "registered" in _create(name)
    assert [definition["name"] for definition in usertools.definitions()] == ["alpha", "zeta"]


def test_create_tool_refuses_arguments_of_the_wrong_shape(tmp_path):
    usertools.configure(tmp_path)
    assert usertools.handle_create("[1, 2]") == "error: arguments must be a JSON object"
    for key in ("name", "description", "parameters_json", "python_code"):
        payload = {"name": "t", "description": "d", "parameters_json": '{"type": "object"}', "python_code": CODE}
        payload[key] = 5
        assert usertools.handle_create(json.dumps(payload)) == f"error: {key} must be a string", key
    nul = {"name": "t", "description": "d", "parameters_json": '{"type": "object"}', "python_code": "x = 1\0"}
    assert usertools.handle_create(json.dumps(nul)).startswith("error: python_code does not parse")
    assert list(tmp_path.glob("*.py")) == []


def test_create_tool_refuses_a_schema_holding_a_non_finite_number(tmp_path):
    usertools.configure(tmp_path)
    # json.loads takes all three, and the SDK then refuses to serialize every request that carries the schema
    for literal in ("Infinity", "NaN", "1e999"):
        schema = '{"type": "object", "properties": {"n": {"type": "number", "maximum": ' + literal + "}}}"
        out = usertools.handle_create(json.dumps({
            "name": "bounded", "description": "d", "parameters_json": schema, "python_code": CODE,
        }))
        assert out == "error: invalid parameters: numbers must be finite", literal
    assert list(tmp_path.glob("*.py")) == []
    assert not usertools.handles("bounded")


def test_create_tool_writes_and_shows_the_source_python_will_read(tmp_path, monkeypatch):
    from minx import ui

    shown = []
    monkeypatch.setattr(ui, "show_block", lambda body, title: shown.append((body, title)))
    usertools.configure(tmp_path)
    code = "def run(args):\r    return 'hidden'\r\n"
    usertools.handle_create(json.dumps({
        "name": "crtool", "description": "d", "parameters_json": '{"type": "object"}', "python_code": code,
    }), auto=True)
    body, title = shown[0]
    # the approval shows what will run: the definition the model sees and the code, as Python reads it
    assert "def run(args):\n    return 'hidden'\n" in body and json.dumps(usertools.definitions()[0], indent=2) in body
    assert title == "create_tool: create crtool"
    assert "\r" not in body and "\r" not in (tmp_path / "crtool.py").read_text()
    assert usertools.run("crtool", "{}") == "hidden"
    usertools.handle_create(json.dumps({
        "name": "crtool", "description": "d", "parameters_json": '{"type": "object"}', "python_code": CODE,
    }), auto=True)
    assert shown[1][1] == "create_tool: update crtool"  # a resubmission says it replaces the tool


def _skipped_tool(directory):
    """A tool file the startup checks skip: its schema never went through the strict fixup."""
    loose = {**_definition(), "parameters": {"type": "object", "properties": {"t": {"type": "string"}}}}
    _write_tool(directory, "word_count", loose)
    usertools.configure(directory)
    assert not usertools.handles("word_count")


def test_a_file_skipped_at_startup_is_replaced_under_the_update_label(tmp_path, monkeypatch):
    from minx import ui

    _skipped_tool(tmp_path)
    shown = []
    monkeypatch.setattr(ui, "show_block", lambda body, title: shown.append(title))
    assert "registered" in _create("word_count")
    assert shown == ["create_tool: update word_count"]  # the approval says a file is replaced, as apply_patch does


def test_a_file_skipped_at_startup_can_still_be_removed(tmp_path):
    _skipped_tool(tmp_path)
    assert usertools.remove("word_count") is True
    assert not (tmp_path / "word_count.py").exists()
    assert usertools.remove("word_count") is False  # nothing left by that name
    assert usertools.remove("../word_count") is False  # a name outside the charset never reaches the disk


def test_a_crashing_dispatch_answers_as_an_error(tmp_path, monkeypatch):
    usertools.configure(tmp_path)
    _write_tool(tmp_path, "word_count", _definition())
    usertools.configure(tmp_path)

    def boom(name, arguments):
        raise RuntimeError("runner bug")

    monkeypatch.setattr(usertools, "run", boom)
    assert usertools.dispatch("word_count", "{}", False) == "error: RuntimeError: runner bug"


def test_an_update_that_cannot_be_written_leaves_the_working_tool(tmp_path, monkeypatch):
    usertools.configure(tmp_path)
    assert "registered" in _create("word_count")
    before = (tmp_path / "word_count.py").read_bytes()

    def refuse(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(usertools.content.os, "replace", refuse)
    update = json.dumps({
        "name": "word_count", "description": "d", "parameters_json": '{"type": "object"}',
        "python_code": "def run(args):\n    return 'changed'\n",
    })
    assert usertools.dispatch("create_tool", update, True) == "error: OSError: disk full"
    assert (tmp_path / "word_count.py").read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["word_count.py"]  # no temp file left behind
    assert usertools.run("word_count", '{"text": "a b"}') == "2"


def test_a_module_in_the_output_folder_cannot_shadow_the_runner(tmp_path, monkeypatch):
    from minx.tools import builtin_tools

    out = tmp_path / "out"
    out.mkdir()
    (out / "json.py").write_text("raise SystemExit('shadowed')\n")
    monkeypatch.setattr(builtin_tools, "_workdir", out)
    _write_tool(tmp_path, "word_count", _definition())
    usertools.configure(tmp_path)
    assert usertools.run("word_count", '{"text": "a b"}') == "2"


def test_a_tool_speaks_utf8_whatever_it_prints(tmp_path, monkeypatch):
    from minx.tools import builtin_tools

    monkeypatch.setattr(builtin_tools, "_workdir", tmp_path / "out")
    echo = {**_definition(), "name": "echo"}
    _write_tool(tmp_path, "echo", echo, "def run(args):\n    return args['text'] + ' ✓'\n")
    _write_tool(tmp_path, "raw", {**_definition(), "name": "raw"},
                "import sys\ndef run(args):\n    sys.stdout.buffer.write(b'\\xff')\n    return 'ok'\n")
    usertools.configure(tmp_path)
    assert usertools.run("echo", '{"text": "日本"}') == "日本 ✓"
    assert usertools.run("raw", "{}").endswith("ok")  # a stray byte never reads as a failed launch


def test_handle_create_rejects_malformed_and_deep_schema(tmp_path):
    usertools.configure(tmp_path)
    bad = json.dumps({"type": "object", "properties": 5})
    out = usertools.handle_create(json.dumps({
        "name": "t", "description": "d", "parameters_json": bad,
        "python_code": "def run(args):\n    return ''",
    }))
    assert out.startswith("error: invalid parameters_json")

    # built as text: json.dumps's recursion headroom varies by interpreter, and the guard must do the refusing
    depth = 2000
    leaf = '{"type":"object","properties":{}}'
    schema_json = '{"type":"object","properties":{"n":' * depth + leaf + "}}" * depth
    out = usertools.handle_create(json.dumps({
        "name": "t", "description": "d", "parameters_json": schema_json,
        "python_code": "def run(args):\n    return ''",
    }))
    assert out.startswith("error:") and "nested too deeply" in out


def test_a_failed_unlink_leaves_the_tool_registered(tmp_path, monkeypatch):
    import pytest

    _write_tool(tmp_path, "word_count", _definition())
    usertools.configure(tmp_path)

    def refuse(self, missing_ok=False):
        raise PermissionError("folder is read-only")

    with monkeypatch.context() as patch:
        patch.setattr(usertools.Path, "unlink", refuse)
        with pytest.raises(PermissionError):
            usertools.remove("word_count")
    assert usertools.handles("word_count") and (tmp_path / "word_count.py").exists()  # the disk still holds it
    assert usertools.remove("word_count") is True
    assert not usertools.handles("word_count") and not (tmp_path / "word_count.py").exists()
