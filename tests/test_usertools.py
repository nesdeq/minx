"""User tool persistence: rendered files must reload through the ast parser."""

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
    try:
        assert usertools.handles("word_count")
        assert usertools.definitions() == [_definition()]
        assert usertools.run("word_count", '{"text": "one two three"}') == "3"
    finally:
        empty = tmp_path / "empty"
        empty.mkdir(exist_ok=True)
        usertools.configure(empty)  # leave the module registry empty


def test_user_tool_runs_in_the_output_folder(tmp_path, monkeypatch):
    from minx.tools import builtin_tools

    writer = {**_definition(), "name": "writer"}
    code = "def run(args):\n    open('made.txt', 'w').write('x')\n    return 'ok'\n"
    (tmp_path / "writer.py").write_text(usertools.render_tool_file(writer, code, "created test"))
    monkeypatch.setattr(builtin_tools, "_workdir", tmp_path / "out")
    usertools.configure(tmp_path)
    try:
        assert usertools.run("writer", "{}") == "ok"
        assert (tmp_path / "out" / "made.txt").read_text() == "x"
    finally:
        empty = tmp_path / "empty"
        empty.mkdir(exist_ok=True)
        usertools.configure(empty)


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
    for keyword in ("not", "if", "then", "else"):
        with pytest.raises(ValueError):
            usertools._strictify({"type": "object", "properties": {}, keyword: {"type": "string"}})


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
    import json

    bad = json.dumps({
        "type": "object",
        "properties": {
            "a": {"type": "array", "properties": {"b": {"type": "object", "not": {}}}}
        },
    })
    try:
        usertools.configure(tmp_path, auto=True)
        out = usertools.handle_create(json.dumps({
            "name": "poisoned", "description": "d",
            "parameters_json": bad, "python_code": CODE,
        }))
        assert out.startswith("error:") and "only valid on an object" in out
        assert list(tmp_path.glob("*.py")) == []  # nothing reached disk
        assert not usertools.handles("poisoned")
    finally:
        empty = tmp_path / "empty"
        empty.mkdir(exist_ok=True)
        usertools.configure(empty)


def test_create_reports_unrenderable_depth_instead_of_crashing(tmp_path):
    # pprint gives out far sooner than _strictify's recursion guard, and unguarded that would crash after approval
    import json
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
    try:
        def boom(*args, **kwargs):
            raise OSError("cannot spawn")

        monkeypatch.setattr(usertools.subprocess, "run", boom)
        out = usertools.run("word_count", "{}")
        assert out.startswith("error:") and "could not be run" in out
    finally:
        empty = tmp_path / "empty"
        empty.mkdir(exist_ok=True)
        usertools.configure(empty)


def test_create_tool_gate_yields_only_to_auto(tmp_path, monkeypatch):
    import json

    import pytest

    from minx import ui

    payload = json.dumps({
        "name": "word_count", "description": "Count words.",
        "parameters_json": json.dumps(
            {"type": "object", "properties": {"text": {"type": ["string", "null"]}}}
        ),
        "python_code": CODE,
    })
    try:
        usertools.configure(tmp_path, auto=True)
        monkeypatch.setattr(ui, "_ask", lambda *a: pytest.fail("the gate must not prompt"))
        assert "registered" in usertools.handle_create(payload)
        assert (tmp_path / "word_count.py").exists()

        usertools.configure(tmp_path)  # without --auto the gate is back, and a decline holds
        asked = []
        monkeypatch.setattr(ui, "confirm", lambda prompt, auto_yes=False: asked.append(auto_yes) or False)
        assert usertools.handle_create(payload) == "user declined to register this tool"
        assert asked == [False]  # the gate is asked with auto off, not answered for the user
    finally:
        empty = tmp_path / "empty"
        empty.mkdir(exist_ok=True)
        usertools.configure(empty)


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


def test_loading_skips_a_tool_file_that_does_not_compile(tmp_path, capsys):
    # TOOL comes first in the file, so a __future__ import in the code parses but is a SyntaxError when compiled
    _write_tool(tmp_path, "word_count", _definition(), "from __future__ import annotations\n\n" + CODE)
    usertools.configure(tmp_path)
    assert not usertools.handles("word_count")
    assert "skipping user tool word_count.py: SyntaxError" in capsys.readouterr().out


def test_create_tool_refuses_code_that_does_not_compile_inside_the_tool_file(tmp_path, monkeypatch):
    import ast
    import json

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


# a walrus in an annotation is a SyntaxError only when usertools' own __future__ annotations reaches compile; the import loader does not inherit it
EAGER_ANNOTATION_CODE = "def f(a: (b := 1)):\n    return a\n\n\ndef run(args):\n    return 'ran ok'\n"


def test_create_tool_accepts_code_that_compiles_the_way_the_import_loader_compiles_it(tmp_path):
    import json

    usertools.configure(tmp_path, auto=True)
    try:
        out = usertools.handle_create(json.dumps({
            "name": "eager", "description": "d", "parameters_json": '{"type": "object"}',
            "python_code": EAGER_ANNOTATION_CODE,
        }))
        assert "registered" in out
        assert usertools.run("eager", "{}") == "ran ok"
    finally:
        empty = tmp_path / "empty"
        empty.mkdir(exist_ok=True)
        usertools.configure(empty)


def test_loading_keeps_a_tool_file_that_compiles_the_way_the_import_loader_compiles_it(tmp_path):
    _write_tool(tmp_path, "word_count", _definition(), EAGER_ANNOTATION_CODE)
    usertools.configure(tmp_path)
    try:
        assert usertools.handles("word_count")
        assert usertools.run("word_count", "{}") == "ran ok"
    finally:
        empty = tmp_path / "empty"
        empty.mkdir(exist_ok=True)
        usertools.configure(empty)


def test_create_tool_refuses_arguments_of_the_wrong_shape(tmp_path):
    import json

    usertools.configure(tmp_path, auto=True)
    assert usertools.handle_create("[1, 2]") == "error: arguments must be a JSON object"
    for key in ("name", "description", "parameters_json", "python_code"):
        payload = {"name": "t", "description": "d", "parameters_json": '{"type": "object"}', "python_code": CODE}
        payload[key] = 5
        assert usertools.handle_create(json.dumps(payload)) == f"error: {key} must be a string", key
    nul = {"name": "t", "description": "d", "parameters_json": '{"type": "object"}', "python_code": "x = 1\0"}
    assert usertools.handle_create(json.dumps(nul)).startswith("error: python_code does not parse")
    assert list(tmp_path.glob("*.py")) == []


def test_create_tool_refuses_a_schema_holding_a_non_finite_number(tmp_path):
    import json

    usertools.configure(tmp_path, auto=True)
    # json.loads takes all three, and the SDK then refuses to serialize every request that carries the schema
    for literal in ("Infinity", "NaN", "1e999"):
        schema = '{"type": "object", "properties": {"n": {"type": "number", "maximum": ' + literal + "}}}"
        out = usertools.handle_create(json.dumps({
            "name": "bounded", "description": "d", "parameters_json": schema, "python_code": CODE,
        }))
        assert out == "error: invalid parameters_json: numbers must be finite", literal
    assert list(tmp_path.glob("*.py")) == []
    assert not usertools.handles("bounded")


def test_create_tool_writes_and_shows_the_source_python_will_read(tmp_path, monkeypatch):
    import json

    from minx import ui

    shown = []
    monkeypatch.setattr(ui, "show_block", lambda body, title: shown.append(body))
    usertools.configure(tmp_path, auto=True)
    code = "def run(args):\r    return 'hidden'\r\n"
    usertools.handle_create(json.dumps({
        "name": "crtool", "description": "d", "parameters_json": '{"type": "object"}', "python_code": code,
    }))
    assert "\r" not in shown[0] and "\r" not in (tmp_path / "crtool.py").read_text()
    assert usertools.run("crtool", "{}") == "hidden"


def test_a_crashing_dispatch_answers_as_an_error(tmp_path, monkeypatch):
    usertools.configure(tmp_path)
    _write_tool(tmp_path, "word_count", _definition())
    usertools.configure(tmp_path)

    def boom(name, arguments):
        raise RuntimeError("runner bug")

    monkeypatch.setattr(usertools, "run", boom)
    assert usertools.dispatch("word_count", "{}") == "error: RuntimeError: runner bug"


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
    import json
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
