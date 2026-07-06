"""User tool persistence: rendered files must reload through the ast parser."""

from minx.tools import usertools


def _definition() -> dict:
    return {
        "type": "function",
        "name": "word_count",
        "description": "Count words.",
        "strict": True,  # regression: json.dumps wrote 'true', breaking reload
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
        assert usertools.exists("word_count")
        assert usertools.definitions() == [_definition()]
        assert usertools.run("word_count", '{"text": "one two three"}') == "3"
    finally:
        usertools.configure(tmp_path)  # leave a clean registry state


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
